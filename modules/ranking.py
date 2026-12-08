from datetime import datetime, timedelta, timezone
import html
import math
import re
import time

from modules.utils import _norm_txt, fmt_bi_mi, fmt_decorrido, fmt_num, parse_br_num

BRT = timezone(timedelta(hours=-3))
MIN_ANOS_DIVIDENDOS = 3

_CONCESSOES_TRANSP_RAIZ = {"ECOR", "RAIL", "MOTV", "CCRO", "STBP", "TPIS", "HBSA"}
_DISTRIB_COMBUSTIVEIS_RAIZ = {"UGPA", "VBBR", "CSAN"}
_REAL_ESTATE_CONSTR_RAIZ = {
    "TRIS", "EZTC", "MELK", "LPSB", "PDGR", "CYRE", "MRVE", "DIRR", "CURY", "PLPL",
    "MDNE", "LAVV", "MTRE", "TEND", "EVEN", "HBOR", "GFSA", "TCSA", "VIVR", "JHSF",
}
_PROPERTIES_SHOPPINGS_RAIZ = {"MULT", "IGTI", "ALOS", "LOGG", "SCAR", "SYNE", "HBRE"}
_FINANCEIRO_ASSET_LIGHT_RAIZ = {"BBSE", "CXSE", "PSSA", "WIZC", "B3SA"}

_HOLDINGS_PURAS_CTRL = {
    "GOAU4": ("GGBR4", 0.82),
    "GOAU3": ("GGBR4", 0.82),
    "ITSA4": ("ITUB4", 0.85),
    "ITSA3": ("ITUB4", 0.85),
    "BRAP4": ("VALE3", 0.82),
    "BRAP3": ("VALE3", 0.82),
}

TRANSMISSORAS_B3 = {
    "TAEE11", "TAEE3", "TAEE4", "ISAE4", "ISAE3", "TRPL4", "TRPL3", "ALUP11", "ALUP3", "ALUP4",
}

SETOR_CURTO = {
    "Intermediários Financeiros": "Bancos",
    "Energia Elétrica": "Energia Elétrica",
    "Água e Saneamento": "Saneamento",
    "Previdência e Seguros": "Seguros",
    "Telecomunicações": "Telecomunicações",
}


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


def calcular_graham(lpa, vpa, roe, eh_ciclica: bool = False, eh_incorporadora: bool = False) -> float | None:
    """Graham ajustado pelo ROE (Ke 14%). ROE baixo penaliza até 0,40; incorporadoras têm teto de ROE em 22%; compounders não cíclicos têm prêmio até 1,65."""
    if lpa is None or vpa is None or float(lpa) <= 0 or float(vpa) <= 0:
        return None
    if roe is None:
        f = 1.0
    elif eh_ciclica:
        f = max(0.40, min(1.0, float(roe) / 14.0))
    else:
        roe_eff = min(float(roe), 22.0) if eh_incorporadora else float(roe)
        if roe_eff <= 16.0:
            f = max(0.40, min(1.15, roe_eff / 14.0))
        else:
            f = min(1.65, 1.15 + ((roe_eff - 16.0) / 30.0) * 0.50)
    return math.sqrt(22.5 * float(lpa) * float(vpa) * f)


def calc_ms(preco_calc: float | None, cotacao: float) -> float | None:
    if preco_calc is None or preco_calc <= 0:
        return None
    return ((preco_calc - cotacao) / preco_calc) * 100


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


def _var_i10_valida(v_i10: float | None, v_yf: float | None) -> float | None:
    """Antes da abertura o Investidor10 zera a variação (0,00%): nesse caso vale a do último pregão (Yahoo)."""
    if v_i10 is not None and abs(float(v_i10)) <= 0.004 and v_yf is not None and abs(float(v_yf)) > 0.004:
        return None
    return v_i10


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


def calcular_score(d: dict, pt_med: float | None, pt_proj: float | None, pt_bazin: float | None, graham: float | None) -> dict:
    cot = float(d.get("cotacao") or 0.0)
    setor_str = str(d.get("setor_oficial") or d.get("setor_nome") or d.get("setor") or "")
    trilha = d.get("trilha") or mapear_trilha(setor_str, str(d.get("subsetor") or ""), str(d.get("segmento") or ""), ticker=str(d.get("ticker") or ""))
    _tk4_sc = str(d.get("ticker") or "").strip().upper()[:4]
    eh_banco_seg = (trilha == "FINANCEIRO") or bool(d.get("eh_banco_seg", False))
    eh_utilities = (trilha == "CONCESSOES_UTILITIES")
    eh_ciclica = (trilha == "COMMODITIES_CICLICAS")
    eh_real_estate = (trilha == "REAL_ESTATE")
    eh_transmissora = bool(d.get("eh_transmissora", False))
    eh_properties_shopping = bool(d.get("eh_properties_shopping", False)) or (_tk4_sc in _PROPERTIES_SHOPPINGS_RAIZ) or ("exploracao de imoveis" in _norm_txt(setor_str))
    eh_fin_asset_light = bool(d.get("eh_fin_asset_light", False)) or (_tk4_sc in _FINANCEIRO_ASSET_LIGHT_RAIZ)
    eh_compounder = bool(d.get("eh_compounder", False))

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
    fcf_yield_raw = d.get("fcf_yield")
    fcf_yield = max(-50.0, min(35.0, float(fcf_yield_raw))) if fcf_yield_raw is not None else None

    dy_12m = float(d.get("dy_12m") or 0.0)
    dpa_12m_v = float(d.get("dpa_12m") or 0.0)
    dpa_med_5a = float(d.get("dpa_med_6a") or 0.0)
    dpa_base = float(d.get("dpa_base") or (min(dpa_12m_v, dpa_med_5a * 1.15) if (dpa_12m_v > 0 and dpa_med_5a > 0) else dpa_12m_v))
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
    dist_min_52s_pct = d.get("dist_min_52s_pct")
    razao_volume = d.get("razao_volume")
    ret_5d_pct = d.get("ret_5d_pct")
    var_dia_pct = d.get("var_dia_pct")
    forca_rel_ibov = d.get("forca_rel_ibov_30d")

    news_score = float(d.get("news_score") or 0.0)
    news_resumo = str(d.get("news_resumo") or "⚪ Neutro")
    news_tem_rj = bool(d.get("news_tem_rj", False)) or ("/ RJ" in news_resumo)
    news_tem_risco_cred = bool(d.get("news_tem_risco_credito", False)) or news_resumo.startswith("🔴 Alerta em Notícias")
    news_tem_opa = bool(d.get("news_tem_opa", False))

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
    # Confirmação da trava Dív.Líq/EBITDA: EBITDA distorcido (ex.: LOGG3 46x com Dív.Bruta/PL 0,59x) ou IFRS16 (ex.: PNVL3)
    ebitda_distorcido = False
    if (not eh_banco_seg) and div_liq_para_trava is not None and float(div_liq_para_trava) > 4.5 and div_brut_patrim is not None:
        _sem_estresse_caixa = (liq_corr is None or float(liq_corr) >= 1.0) and not (div_liq_fco is not None and float(div_liq_fco) < 0.0)
        if float(div_brut_patrim) <= 1.2 and _sem_estresse_caixa:
            if float(div_liq_para_trava) > 6.0 and float(div_brut_patrim) <= 0.8:
                ebitda_distorcido = True  # múltiplos de EBITDA não confiáveis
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

    # === 0.1) DIVIDENDO RECORRENTE (sanitizado contra proventos extraordinários / redução de capital) ===
    historico_div_ok = anos_hist >= MIN_ANOS_DIVIDENDOS
    payout_12m_chk = (dpa_12m_v / float(lpa)) if (lpa is not None and float(lpa) > 0.0) else None
    eh_provento_extra = bool(
        (payout_12m_chk is not None and payout_12m_chk > 1.05)
        or bool(d.get("bazin_pico"))
        or dy_12m > 18.0
    )
    if eh_provento_extra and cot > 0:
        _lpa_teto_d = float(lpa) * 0.85 if (lpa is not None and float(lpa) > 0.0) else (cot * 0.14)
        _ref_med_d = (dpa_med_5a * 1.15) if dpa_med_5a > 0 else (float(lpa) * 0.50 if (lpa is not None and float(lpa) > 0.0) else (cot * 0.08))
        dpa_rec_score = min(_ref_med_d, _lpa_teto_d)
        dy_rec = min(dy_12m, (dpa_rec_score / cot) * 100.0, 14.0)
        if not historico_div_ok:
            dy_rec *= (0.45 + 0.15 * min(anos_hist, 2))
    elif historico_div_ok and dpa_med_5a > 0 and cot > 0:
        dy_rec = min(dy_12m, (dpa_base / cot) * 100.0)
    else:
        # Histórico curto (< 3 anos): desconto gradual conforme anos disponíveis (0a=45%, 1a=60%, 2a=75%)
        f_hist_curto = 0.45 + 0.15 * min(anos_hist, 2)
        dy_rec = min(dy_12m, 14.0) * f_hist_curto

    # === 1) VALUATION ROBUSTO: TRIPÉ DE MÉTODOS INDEPENDENTES + MS ===
    bazin_no_tripe = (
        pt_bazin
        if (
            historico_div_ok
            and pt_bazin is not None
            and (roe is None or roe > 0.0)
            and not (cot > 0.0 and float(pt_bazin) < cot * 0.15 and dy_12m < 1.5)
            and not (eh_compounder and ((payout_12m_chk is not None and payout_12m_chk < 0.35) and dy_12m < 4.0))
        )
        else None
    )
    pt_compounder = d.get("pt_compounder")
    pt_pvp_ciclico = d.get("pt_pvp_ciclico")
    _eh_bdr_sc = str(d.get("ticker") or "").strip().upper().endswith(("32", "33", "34", "35"))
    _bdr_vpa_dist = _eh_bdr_sc and pvp is not None and float(pvp) > 5.0 and roe is not None and float(roe) > 50.0
    rotulo_slot_graham = "Graham Adj"
    motivo_graham_excl = None
    if eh_compounder and pt_compounder is not None and float(pt_compounder) > 0:
        graham_no_tripe = float(pt_compounder)
        rotulo_slot_graham = "P/L Justo (Compounder)"
        if graham is not None:
            motivo_graham_excl = "perfil Compounder (Graham substituído por P/L Justo)"
    elif eh_ciclica:
        graham_no_tripe = float(pt_pvp_ciclico) if (pt_pvp_ciclico is not None and float(pt_pvp_ciclico) > 0) else None
        rotulo_slot_graham = "P/VP Cíclico"
        if graham is not None:
            motivo_graham_excl = "perfil Commodities Cíclicas (Graham substituído por P/VP cíclico)"
    elif _bdr_vpa_dist:
        graham_no_tripe = None
        motivo_graham_excl = "BDR com VPA/ROE sem paridade cambial validada"
    elif eh_fin_asset_light and roe is not None and float(roe) >= 20.0:
        graham_no_tripe = None
        motivo_graham_excl = "perfil Financeiro Asset-Light (VPA não representa ativos geradores)"
    elif roe is not None and roe < 4.0:
        # Graham com lucro deprimido (ROE < 4%) gera preço justo irreal: fica fora do tripé
        graham_no_tripe = None
        motivo_graham_excl = "lucro deprimido (ROE < 4%)"
    else:
        graham_no_tripe = graham

    # Prejuízo/destruição de capital: sem preço justo nem margem de segurança (evita falsos superdescontos)
    prej_conflito = bool(d.get("roe_fontes_corrigido")) and (marg_ebit is None or float(marg_ebit) > 0.0)
    prejuizo_sem_valuation = bool(
        (roe is not None and float(roe) <= 0.0)
        or ((not prej_conflito) and (not eh_banco_seg) and (
            (lpa is not None and float(lpa) <= 0.0) or (marg_liq is not None and float(marg_liq) < 0.0)
        ))
    )

    vpa_invalido = (vpa is not None and float(vpa) <= 0.0)
    bazin_outlier_inf = False
    if vpa_invalido or news_tem_rj or prejuizo_sem_valuation:
        bazin_no_tripe = None
        graham_no_tripe = None
        pt_mult_no_tripe = None
        pts_tripe = []
    else:
        pt_mult_no_tripe = pt_mult_justo
        if bazin_no_tripe and graham_no_tripe and pt_mult_no_tripe:
            _min_gm = min(float(graham_no_tripe), float(pt_mult_no_tripe))
            _max_gm = max(float(graham_no_tripe), float(pt_mult_no_tripe))
            # Regra estrita de expulsão do Bazin: só sai por outlier inferior quando a empresa realmente retém caixa saudável com alto crescimento
            _pode_expulsar_bazin = bool(
                payout_12m_chk is not None and 0.0 <= payout_12m_chk <= 0.35
                and dy_12m < 4.0
                and fcf_yield is not None and float(fcf_yield) >= 3.0
                and cresc_rec_5a is not None and float(cresc_rec_5a) >= 10.0
                and roe is not None and float(roe) >= 15.0
            )
            if _pode_expulsar_bazin and (_max_gm / _min_gm <= 2.2) and float(bazin_no_tripe) < 0.35 * _min_gm:
                bazin_no_tripe = None
                bazin_outlier_inf = True
        pts_tripe = [float(x) for x in (bazin_no_tripe, graham_no_tripe, pt_mult_no_tripe) if x is not None and float(x) > 0]
    ms_bruta = None
    n_metodos = len(pts_tripe)
    fator_confianca = 0.65 if n_metodos == 1 else (0.85 if n_metodos == 2 else 1.0)
    # Métodos muito divergentes indicam dado inconsistente (split, unidade, lucro ou provento atípico): reduz a confiança
    dispersao = (max(pts_tripe) / min(pts_tripe)) if n_metodos >= 2 else 1.0
    fator_confianca = min(
        fator_confianca,
        _interp(dispersao, ((2.5, 1.0), (3.5, 0.70), (4.5, 0.70), (5.5, 0.55), (7.5, 0.55), (8.5, 0.35))),
    )

    if pts_tripe and cot > 0:
        pts_ord = sorted(pts_tripe)
        if len(pts_ord) == 3:
            pt_justo_consolidado = pts_ord[1]
        elif len(pts_ord) == 2:
            if eh_ciclica and pt_mult_no_tripe and graham_no_tripe and not bazin_no_tripe:
                pt_justo_consolidado = (0.60 * float(pt_mult_no_tripe)) + (0.40 * float(graham_no_tripe))
            elif bazin_outlier_inf:
                pt_justo_consolidado = (0.75 * pts_ord[0]) + (0.25 * pts_ord[1])
            else:
                m_lo, m_hi = pts_ord[0], pts_ord[1]
                peso_hi = _interp(m_hi / m_lo, ((1.5, 0.50), (2.2, 0.35)))
                pt_justo_consolidado = (1.0 - peso_hi) * m_lo + peso_hi * m_hi
                if (m_hi / m_lo) > 2.5:
                    pt_justo_consolidado = min(pt_justo_consolidado, 1.50 * m_lo)
        else:
            pt_justo_consolidado = pts_ord[0]
        # Trava 1,5x Bazin em cíclicas só quando distribui dividendos relevantes (não penaliza retentoras de capex como SUZB3/PRIO3)
        _cic_retentora = (dy_rec < 3.0) or (payout_12m_chk is not None and payout_12m_chk < 0.25)
        if eh_ciclica and (not _cic_retentora) and bazin_no_tripe and (roe is not None and float(roe) >= 14.0):
            pt_justo_consolidado = min(pt_justo_consolidado, 1.5 * float(bazin_no_tripe))
        ms_bruta_raw = ((pt_justo_consolidado - cot) / pt_justo_consolidado) * 100.0 if pt_justo_consolidado > 0 else -100.0
        ms_bruta = max(-100.0, min(100.0, ms_bruta_raw))
        ms_consolidada = max(-100.0, min(100.0, ms_bruta_raw))
        ms_para_pts = max(-40.0, min(45.0 if eh_ciclica else 60.0, ms_consolidada))
        pts_ms = max(0.0, min(26.0, ((ms_para_pts + 40.0) / 100.0) * 26.0)) * fator_confianca
    else:
        pt_justo_consolidado = None
        ms_consolidada = None
        pts_ms = 0.0

    # === 2) FAIXA DE PREÇO DO MODELO: derivada do MESMO preço justo usado na margem de segurança ===
    _cic_saud_fp = eh_ciclica and (div_liq_efetiva is None or float(div_liq_efetiva) <= 1.5) and (fcf_yield is not None and float(fcf_yield) > 0.0)
    mult_teto, mult_sobre = ((0.85, 1.15) if _cic_saud_fp else (0.75, 1.05)) if eh_ciclica else (0.85, 1.15)
    if pt_justo_consolidado and pt_justo_consolidado > 0:
        preco_teto_modelo = pt_justo_consolidado * mult_teto
        preco_sobrepreco = pt_justo_consolidado * mult_sobre
    else:
        preco_teto_modelo = None
        preco_sobrepreco = None

    # === 2.1) ALERTAS DE QUALIDADE DOS DADOS (impedem veredito de compra e reduzem o Score LP) ===
    ebitda_inconsistente = bool(d.get("ebitda_inconsistente", False))
    alertas_graves = []
    if dy_12m > 25.0:
        alertas_graves.append(f"DY de {fmt_num(dy_12m, 1)}% é extraordinário ou dado distorcido")
    _eh_caixa_liq_rec = (div_brut_patrim is not None and float(div_brut_patrim) <= 0.25 and marg_liq is not None and float(marg_liq) <= 35.0)
    if (not eh_banco_seg) and marg_liq is not None and (
        marg_liq > 60.0
        or (
            (not _eh_caixa_liq_rec)
            and marg_ebit is not None
            and (
                (marg_liq > 10.0 and marg_liq > max(marg_ebit, 0.0) * 1.5 and (marg_liq - marg_ebit) > 10.0)
                or (marg_liq > 25.0 and marg_ebit > 0.0 and marg_liq > marg_ebit * 1.25 and (marg_liq - marg_ebit) > 5.0)
            )
            and ((div_brut_patrim is None or float(div_brut_patrim) > 0.25) or float(marg_liq) > 35.0)
        )
    ):
        alertas_graves.append("lucro acima do resultado operacional (possível ganho não recorrente)")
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

    split_susp = bool(d.get("split_suspeito"))
    if split_susp:
        alertas_graves.append("cotação divergente entre fontes (provável grupamento/desdobramento): múltiplos não confiáveis")
    if news_tem_opa:
        alertas_graves.append("possível troca de controle / OPA nas notícias recentes")

    # === 3) SCORE LONGO PRAZO (100 pts exatos, curvas côncavas): Val(45) + Rent(28) + Saúde(27) ===
    if eh_banco_seg:
        if eh_fin_asset_light:
            pts_pl_m = _concava(max(0.0, 22.0 - pl), 12.0, 9.0) if (pl and pl > 0) else 0.0
            pts_pvp_m = _concava(max(0.0, 6.0 - pvp), 4.0, 3.0) if (pvp and pvp > 0) else 0.0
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
            pts_mult = _concava(max(0.0, 2.2 - pvp), 1.3, 12.0) if (pvp and pvp > 0) else 0.0
        else:
            pts_ev = _concava(max(0.0, 15.0 - ev_ebitda), 7.0, 6.0) if (ev_ebitda and ev_ebitda > 0) else 0.0
            pts_pvp_m = _concava(max(0.0, 2.2 - pvp), 1.3, 6.0) if (pvp and pvp > 0) else 0.0
            pts_mult = min(12.0, pts_ev + pts_pvp_m)
    else:
        pts_pvp_m = (_concava(max(0.0, 2.6 - pvp), 1.4, 3.6) + (1.0 if pvp < 1.0 else 0.0)) if (pvp and pvp > 0) else 0.0
        pl_teto_g = 28.0 if eh_compounder else 20.0
        pts_pl_m = _concava(max(0.0, pl_teto_g - pl), 13.0, 5.0) if (pl and pl > 0) else 0.0
        ev_lim = 11.0 if eh_utilities else (16.0 if eh_compounder else 12.0)
        pts_ev = _concava(max(0.0, ev_lim - ev_ebitda), 5.5, 2.4) if (ev_ebitda and ev_ebitda > 0) else 0.0
        pts_mult = min(12.0, pts_pvp_m + pts_pl_m + pts_ev)

    if eh_ciclica and fcf_yield is not None:
        pts_div = min(7.0, _concava(max(0.0, dy_rec), 7.5, 4.0) + _concava(max(0.0, fcf_yield), 10.0, 3.0))
    elif dy_12m <= 0.0 and dpa_med_5a <= 0.0 and anos_hist <= 0:
        pts_div = 0.0
    else:
        pts_div = min(7.0, _concava(max(0.0, dy_rec), 9.0, 4.9) + (min(2.1, (min(anos_hist, 6) / 6.0) * 2.1) if anos_hist > 0 else 0.0))
    # Empresa eficiente que reinveste (DY baixo, ROE alto): bônus com entrada gradual por ROE e DY
    if trilha == "GERAL_VAREJO_TECH_IND" and roe is not None:
        peso_reinv = _interp(roe, ((14.0, 0.0), (18.0, 1.0))) * _interp(dy_12m, ((2.5, 1.0), (4.0, 0.0)))
        if peso_reinv > 0.0:
            pts_reinv = min(7.0, _concava(max(0.0, dy_rec), 5.0, 3.0) + (min(anos_hist, 5) / 5.0) * 1.5 + (3.2 if eh_compounder else 2.2))
            pts_div += peso_reinv * max(0.0, pts_reinv - pts_div)
    # DY extremo costuma refletir lucro não recorrente ou preço em colapso: não é premiado como renda sustentável
    pts_div = min(pts_div, _interp(dy_12m, ((14.0, 7.0), (18.0, 2.8))))
    # Retorno abaixo do custo de capital: P/VP baixo e margem de segurança alta são menos confiáveis
    roe_ref_val = roe
    if roic is not None and not eh_banco_seg and (roe_ref_val is None or roic > roe_ref_val):
        roe_ref_val = roic
    fator_roe_val = 1.0 if (roe_ref_val is None or roe_ref_val >= 12.0) else max(0.50, roe_ref_val / 12.0)
    isenta_ciclica_vale = bool(
        eh_ciclica
        and ev_ebitda is not None and 0.0 < float(ev_ebitda) <= 6.0
        and (div_liq_efetiva is None or float(div_liq_efetiva) <= 1.5)
        and (
            (fcf_yield is not None and float(fcf_yield) > 0.0)
            or (roic is not None and float(roic) >= 8.0)
        )
    )
    if isenta_ciclica_vale:
        fator_roe_val = max(fator_roe_val, 0.90 if (roe_ref_val is not None and roe_ref_val < 8.0) else 1.0)
    pts_val_lp = min(45.0, pts_ms + pts_mult * fator_roe_val + pts_div)

    # 3.2 Rentabilidade (28 pts) pelas 5 Trilhas com curvas côncavas estendidas (evita saturação) e conversão de caixa
    _ey_conv = (float(lpa) / cot * 100.0) if (lpa is not None and float(lpa) > 0.0 and cot > 0.0) else None
    _conv_caixa = max(0.0, min(1.2, float(fcf_yield) / _ey_conv)) if (fcf_yield is not None and _ey_conv and _ey_conv > 0.0) else None
    if eh_banco_seg:
        pts_roe_lp = 0.0 if (roe is None or roe <= 0) else _concava(roe, 24.0, 18.5, k=1.8)
        cresc_lpa_ref = cresc_lucro_5a if cresc_lucro_5a is not None else cresc_rec_5a
        if cresc_lpa_ref is not None:
            pts_estab = max(1.0 if (pl and pl > 0) else 0.0, min(9.5, _concava(max(0.0, cresc_lpa_ref + 5.0), 22.0, 9.5, k=1.8)))
        elif marg_liq is not None and marg_liq > 0.0:
            pts_estab = _concava(marg_liq, 22.0, 9.5, k=1.8)
        else:
            pts_estab = 6.0 if (pl and pl > 0 and roe and roe >= 10.0) else (3.0 if (pl and pl > 0) else 0.0)
        pts_rent_lp = min(28.0, pts_roe_lp + pts_estab)
    elif eh_utilities:
        pts_roic_lp = _concava(roic, 16.0, 10.5, k=1.8) if (roic and roic > 0) else (_concava(roe, 20.0, 10.5, k=1.8) if (roe and roe > 0) else 0.0)
        pts_roe_lp = _concava(roe, 20.0, 9.0, k=1.8) if (roe and roe > 0) else 0.0
        pts_me_lp = _concava(marg_ebit, 32.0, 6.0, k=1.8) if (marg_ebit and marg_ebit > 0) else (_concava(marg_liq, 22.0, 6.0, k=1.8) if (marg_liq and marg_liq > 0) else 0.0)
        pts_cc_u = (_conv_caixa / 1.2) * 2.5 if _conv_caixa is not None else 1.2
        pts_rent_lp = min(28.0, pts_roic_lp + pts_roe_lp + pts_me_lp + pts_cc_u)
    elif eh_ciclica:
        pts_roic_lp = _concava(roic, 20.0, 10.0, k=1.8) if (roic and roic > 0) else (_concava(roe, 22.0, 10.0, k=1.8) if (roe and roe > 0) else 0.0)
        pts_meb_lp = _concava(marg_ebit, 28.0, 7.0, k=1.8) if (marg_ebit and marg_ebit > 0) else (_concava(marg_liq, 20.0, 7.0, k=1.8) if (marg_liq and marg_liq > 0) else 0.0)
        roe_ciclo = roe
        if roic is not None and float(roic) > 0.0:
            # Em vales cíclicos/provisões pontuais (ex.: VALE3 LTM), ancora ROE de longo prazo em ROIC*1.1 até 15%
            if isenta_ciclica_vale or (pl is not None and float(pl) > 35.0):
                roe_ciclo = max(float(roe or 0.0), min(float(roic) * 1.10, 15.0))
            else:
                roe_ciclo = max(float(roe or 0.0), min(float(roic) * 0.90, 15.0))
        pts_roe_lp = _concava(roe_ciclo, 20.0, 11.0, k=1.8) if (roe_ciclo and roe_ciclo > 0) else 0.0
        pts_rent_lp = min(28.0, pts_roic_lp + pts_meb_lp + pts_roe_lp)
    elif eh_real_estate:
        _roe_re_cap = 0.0 if roe is None else (float(roe) if eh_properties_shopping else min(float(roe), 22.0))
        pts_roe_lp = _concava(_roe_re_cap, 22.0, 11.5, k=1.8) if (roe is not None and _roe_re_cap > 0) else 0.0
        mb_ref = marg_bruta if marg_bruta is not None else marg_ebit
        pts_mb_lp = _concava(mb_ref, 40.0, 7.0, k=1.8) if (mb_ref and mb_ref > 0) else 0.0
        if roic is not None and roic > 0:
            pts_roic_re = _concava(roic, 15.0, 6.5, k=1.8)
        elif marg_liq is not None and marg_liq > 0:
            pts_roic_re = _concava(min(marg_liq, 25.0), 20.0, 6.5, k=1.8)
        else:
            pts_roic_re = 0.0
        pts_cc_re = (_conv_caixa / 1.2) * 3.0 if _conv_caixa is not None else 1.2
        pts_rent_lp = min(28.0, pts_roe_lp + pts_mb_lp + pts_roic_re + pts_cc_re)
    else:
        pts_roe_lp = _concava(roe, 26.0, 10.5, k=1.8) if (roe and roe > 0) else 0.0
        pts_roic_lp = _concava(roic, 21.0, 9.0, k=1.8) if (roic and roic > 0) else (_concava(roe, 24.0, 9.0, k=1.8) if (roe and roe > 0) else 0.0)
        pts_ml_lp = _concava(marg_liq, 18.0, 5.5, k=1.8) if (marg_liq and 0 < marg_liq <= 100.0) else 0.0
        pts_cc_g = (_conv_caixa / 1.2) * 3.0 if _conv_caixa is not None else 1.3
        pts_rent_lp = min(28.0, pts_roe_lp + pts_roic_lp + pts_ml_lp + pts_cc_g)
    if (not eh_banco_seg) and marg_liq is not None and float(marg_liq) > 60.0:
        pts_rent_lp = min(pts_rent_lp, 19.5 if float(marg_liq) <= 100.0 else 16.0)

    # 3.3 Saúde & Solvência (27 pts) pelas 5 Trilhas + sub-perfis (curvas contínuas para evitar saturação 27/27)
    if eh_banco_seg:
        pts_prov = _concava(float(anos_divs_consec), 8.0, 9.0, k=1.8) if anos_divs_consec > 0 else 0.0
        cresc_b = cresc_rec_5a if cresc_lucro_5a is not None else None
        pts_cresc = _concava(max(0.0, cresc_b + 5.0), 20.0, 9.0, k=1.8) if cresc_b is not None else 3.5
        if lpa is None:
            pts_solv = 4.5
        elif lpa <= 0.0 or (roe is not None and roe <= 0.0):
            pts_solv = 0.0
        elif dpa_12m_v <= 0.0:
            pts_solv = 3.5
        else:
            payout_b = dpa_12m_v / float(lpa)
            if 0.25 <= payout_b <= 0.85:
                pts_solv = 9.0
            elif payout_b < 0.25:
                pts_solv = 6.3
            elif payout_b <= 1.05:
                pts_solv = 4.5
            else:
                pts_solv = 1.8
        f_roe_b = max(0.40, min(1.0, float(roe) / 22.0)) if roe is not None else 0.70
        pts_saude_lp = min(27.0, ((pts_prov * 0.70 + pts_solv * 0.85) * f_roe_b) + pts_cresc)
    elif eh_utilities:
        _dl_s = None if (ebitda_distorcido or ebitda_inconsistente) else div_liq_efetiva
        if _dl_s is not None:
            pts_divida = _interp(_dl_s, ((0.0, 12.6), (1.0, 11.8), (2.2, 10.2), (3.5, 7.8), (4.8, 1.5), (5.5, 0.0)))
        elif div_brut_patrim is not None:
            pts_divida = 6.9 if div_brut_patrim <= 1.2 else (4.5 if div_brut_patrim <= 3.0 else max(0.0, 4.5 - (div_brut_patrim - 3.0) * 2.2))
        else:
            pts_divida = 6.0
        pts_liq = _concava(max(0.0, liq_corr - 0.5), 1.3, 3.6, k=1.8) if liq_corr is not None else 1.8
        pts_marg_estab = 0.0
        if marg_ebit is not None and marg_ebit > 0.0:
            pts_marg_estab = _concava(marg_ebit, 28.0, 6.3, k=1.8)
        elif roic is not None and roic >= 9.0:
            pts_marg_estab = 4.8
        pts_cresc_u = _concava(max(0.0, cresc_rec_5a + 5.0), 20.0, 4.5, k=1.8) if cresc_rec_5a is not None else 2.2
        pts_saude_lp = min(27.0, pts_divida + pts_liq + pts_marg_estab + pts_cresc_u)
        if _dl_s is None:
            pts_saude_lp = min(pts_saude_lp, 20.5)
    elif eh_ciclica:
        _dl_s = None if (ebitda_distorcido or ebitda_inconsistente) else div_liq_efetiva
        if _dl_s is not None:
            pts_divida = _interp(_dl_s, ((-0.5, 14.4), (0.5, 13.4), (1.5, 11.2), (2.5, 8.5), (4.0, 0.0)))
        elif div_brut_patrim is not None:
            pts_divida = 7.6 if div_brut_patrim <= 0.6 else max(0.0, 7.6 - ((div_brut_patrim - 0.6) / 2.4) * 7.6)
        else:
            pts_divida = 5.4
        if fcf_yield is not None:
            pts_fcf_c = max(0.0, min(9.0, 2.0 + _concava(max(0.0, fcf_yield), 11.0, 7.0, k=1.8)))
        elif roic is not None and roic > 0:
            pts_fcf_c = min(4.5, _concava(roic, 18.0, 3.6, k=1.8) + (0.9 if dy_12m >= 5.0 else 0.0))
        else:
            pts_fcf_c = 2.7
        pts_liq = _concava(max(0.0, liq_corr - 0.4), 1.3, 3.6, k=1.8) if liq_corr is not None else 1.8
        pts_saude_lp = min(27.0, pts_divida + pts_fcf_c + pts_liq)
        if _dl_s is None:
            pts_saude_lp = min(pts_saude_lp, 20.5)
    elif eh_real_estate:
        _dl_s = None if (ebitda_distorcido or ebitda_inconsistente) else div_liq_efetiva
        if eh_properties_shopping:
            if _dl_s is not None:
                pts_div_re = _interp(_dl_s, ((0.0, 13.5), (1.5, 12.2), (2.8, 10.0), (4.2, 6.5), (6.0, 0.0)))
            elif div_brut_patrim is not None:
                pts_div_re = 7.4 if div_brut_patrim <= 0.8 else max(0.0, 7.4 - (div_brut_patrim - 0.8) * 3.5)
            else:
                pts_div_re = 6.0
        else:
            if div_brut_patrim is not None:
                pts_div_re = _interp(div_brut_patrim, ((0.0, 13.5), (0.3, 12.6), (0.8, 10.2), (1.5, 7.0), (2.5, 0.0)))
            else:
                pts_div_re = 6.7
            if _dl_s is not None and _dl_s > 2.5:
                pts_div_re = max(0.0, pts_div_re - min(7.2, (_dl_s - 2.5) * 1.8))
        pts_liq_re = _concava(max(0.0, liq_corr - 0.6), 1.8, 7.2, k=1.8) if liq_corr is not None else 3.6
        pts_giro_re = _concava(max(0.0, cresc_rec_5a + 5.0), 22.0, 6.3, k=1.8) if cresc_rec_5a is not None else 3.1
        penal_fcf_re = 0.0
        if (not eh_properties_shopping) and fcf_yield is not None and float(fcf_yield) < -5.0:
            penal_fcf_re = min(6.0, 2.5 + abs(float(fcf_yield) + 5.0) * 0.18)
        pts_saude_lp = max(0.0, min(27.0, pts_div_re + pts_liq_re + pts_giro_re - penal_fcf_re))
        if _dl_s is None:
            pts_saude_lp = min(pts_saude_lp, 21.0)
    else:
        _dl_s = None if (ebitda_distorcido or ebitda_inconsistente) else div_liq_efetiva
        if _dl_s is not None:
            pts_divida = _interp(_dl_s, ((-0.5, 10.8), (0.5, 9.9), (1.5, 8.2), (3.0, 4.5), (4.5, 0.0)))
        elif div_brut_patrim is not None:
            pts_divida = 6.5 if div_brut_patrim <= 0.4 else max(0.0, 6.5 - ((div_brut_patrim - 0.4) / 2.6) * 6.5)
        else:
            pts_divida = 4.5
        pts_liq = _concava(max(0.0, liq_corr - 0.6), 1.6, 7.2, k=1.8) if liq_corr is not None else 3.6
        pts_cresc = _concava(max(0.0, cresc_rec_5a + 5.0), 22.0, 9.0, k=1.8) if cresc_rec_5a is not None else 3.6
        pts_saude_lp = min(27.0, pts_divida + pts_liq + pts_cresc)
        if _dl_s is None:
            pts_saude_lp = min(pts_saude_lp, 20.5)

    pts_news_lp = 0.0
    score_lp_bruto = pts_val_lp + pts_rent_lp + pts_saude_lp

    # === 4) TRAVA ANTI-ARMADILHA (VALUE TRAP) ===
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
    _set_norm_vt = _norm_txt(setor_str)
    eh_concessao_infra_saud = bool(
        (eh_utilities or (_tk4_sc in _CONCESSOES_TRANSP_RAIZ) or any(k in _set_norm_vt for k in ("transporte", "energia eletrica", "agua e saneamento")))
        and div_liq_para_trava is not None and div_liq_para_trava <= 5.5
        and (liq_corr is None or float(liq_corr) >= 1.0)
        and (roe is not None and float(roe) >= 8.0)
        and (marg_ebit is not None and float(marg_ebit) >= 20.0)
    )
    alav_ebitda_critica = bool(
        (not ebitda_distorcido)
        and (not ebitda_inconsistente)
        and div_liq_para_trava is not None
        and div_liq_para_trava > 4.5
        and trilha in ("CONCESSOES_UTILITIES", "GERAL_VAREJO_TECH_IND", "COMMODITIES_CICLICAS")
        and not (eh_transmissora and div_liq_fco is not None and div_liq_fco <= 4.5)
        and not eh_ifrs16_saudavel
        and not eh_concessao_infra_saud
    )
    if alav_ebitda_critica:
        armadilha_motivos.append(f"alavancagem perigosa (Dív.Líq/EBITDA {fmt_num(div_liq_para_trava)}x > 4,5x)")
    if eh_real_estate and (not ebitda_distorcido) and (not ebitda_inconsistente) and div_liq_para_trava is not None and ((div_liq_para_trava > 6.5 and (roe is None or roe < 8.0)) or div_liq_para_trava > 15.0):
        armadilha_motivos.append(f"alavancagem perigosa (Dív.Líq/EBITDA {fmt_num(div_liq_para_trava)}x)")
    if (
        (not eh_banco_seg)
        and (roe is not None and float(roe) < 3.0)
        and (liq_corr is not None and float(liq_corr) < 1.0)
        and (div_liq_efetiva is not None and float(div_liq_efetiva) > 4.0)
    ):
        armadilha_motivos.append(f"fragilidade operacional/caixa (ROE {fmt_num(roe, 1)}%, Liq.Corr {fmt_num(liq_corr)}x e Dív.Líq/EBITDA {fmt_num(div_liq_efetiva)}x)")
    if alav_dpl_critica:
        armadilha_motivos.append(f"alavancagem perigosa (Dív/PL {fmt_num(div_brut_patrim)}x > 3,0x)")
    if news_tem_rj:
        armadilha_motivos.append("risco de falência / recuperação judicial")

    eh_value_trap = len(armadilha_motivos) > 0
    lp_soma_raw = score_lp_bruto
    # Valuation instável ou alertas graves: trava transparente sem compressão 15/35
    teto_lp_instavel = None
    if dispersao > 4.5 and score_lp_bruto > 80.0:
        teto_lp_instavel = _interp(dispersao, ((4.5, score_lp_bruto), (5.5, 80.0)))
    if split_susp:
        teto_lp_instavel = 45.0 if teto_lp_instavel is None else min(teto_lp_instavel, 45.0)
    if len(alertas_graves) >= 2:
        teto_lp_instavel = 70.0 if teto_lp_instavel is None else min(teto_lp_instavel, 70.0)
    if (not eh_banco_seg) and (not eh_properties_shopping) and roic is not None and float(roic) <= 0.0:
        teto_lp_instavel = 68.0 if teto_lp_instavel is None else min(teto_lp_instavel, 68.0)
    # Retorno sobre o patrimônio abaixo de 5%: isenta cíclicas baratas (EV/EBITDA <= 6,0x, Dív.Líq/EBITDA <= 1,5x e FCF > 0 ou ROIC >= 8%)
    if roe is not None and 0.0 < float(roe) < 5.0 and not isenta_ciclica_vale:
        teto_lp_instavel = 62.0 if teto_lp_instavel is None else min(teto_lp_instavel, 62.0)
    if teto_lp_instavel is not None and score_lp_bruto > teto_lp_instavel - 8.0:
        score_lp_bruto = _teto_suave(score_lp_bruto, teto_lp_instavel, faixa=8.0, topo_in=100.0)
    lp_pos_teto = min(score_lp_bruto, 50.0) if eh_value_trap else min(100.0, score_lp_bruto)
    fator_alerta = 1.0 if not alertas_graves else (0.92 if len(alertas_graves) == 1 else 0.85)
    score_lp = round(lp_pos_teto * fator_alerta, 1)

    # === 5) SCORE CURTO PRAZO (0 a 100): Médias(21)+Estrutura(4) + IFR(25) + Vol(17.5) + IBOV(17.5) + News(15) ===
    atr_pct = d.get("atr_pct")
    if mm20 is None and mm50 is None and mm200 is None:
        pts_medias = 0.0  # médias indisponíveis (N/D) não geram pontos
    else:
        if dist_mm200_pct is None:
            pts_mm200 = 2.8
        else:
            pts_mm200 = _interp(dist_mm200_pct, ((-15.0, 0.0), (-6.0, 4.0), (-1.0, 7.2), (2.0, 8.5), (16.0, 8.5), (32.0, 2.5)))

        d50_calc = dist_mm50_pct if dist_mm50_pct is not None else (((cot / mm50) - 1.0) * 100.0 if (mm50 is not None and mm50 > 0 and cot > 0) else None)
        if d50_calc is None:
            pts_mm50_al = 3.0
        else:
            pts_mm50_al = _interp(d50_calc, ((-7.0, 1.5), (-2.0, 6.25), (10.0, 6.25), (22.0, 1.5)))

        if dist_mm20_pct is None:
            pts_mm20_tac = 3.0
        else:
            pts_mm20_tac = _interp(dist_mm20_pct, ((-6.0, 0.0), (-4.0, 3.2), (-1.5, 6.25), (4.0, 6.25), (6.5, 3.0), (8.5, 0.0)))
            if mm20_incl_pos is False:
                pts_mm20_tac = min(3.2, pts_mm20_tac)

        pts_estrut = 0.0
        if mm20 is not None and mm50 is not None and mm200 is not None and mm20 > 0 and mm50 > 0 and mm200 > 0:
            if mm20 > mm50 and mm50 > mm200:
                pts_estrut = 4.0
            elif mm20 > mm50:
                pts_estrut = 2.0

        pts_medias = min(25.0, pts_mm200 + pts_mm50_al + pts_mm20_tac + pts_estrut)
        # Sem confirmação de fluxo/volume (< 0,85x), limita pontuação de médias (evita papéis secando no topo de CP)
        if razao_volume is not None and float(razao_volume) < 0.85:
            pts_medias *= 0.80

    rompimento_mm20_forte = bool(
        mm20 is not None and mm20 > 0 and cot > mm20 and mm20_incl_pos
        and razao_volume is not None and float(razao_volume) >= 1.4
        and ret_5d_pct is not None and float(ret_5d_pct) >= 2.5
    )
    d200_val_cp = dist_mm200_pct if dist_mm200_pct is not None else (((cot / mm200) - 1.0) * 100.0 if (mm200 is not None and mm200 > 0 and cot > 0) else None)
    d50_val_cp = dist_mm50_pct if dist_mm50_pct is not None else (((cot / mm50) - 1.0) * 100.0 if (mm50 is not None and mm50 > 0 and cot > 0) else None)
    trava_ifr_mm200 = bool(
        d200_val_cp is not None and d200_val_cp < -5.0
        and (mm20_incl_pos is not True)
        and (d50_val_cp is None or d50_val_cp < -3.0)
        and not rompimento_mm20_forte
    )
    teto_ifr_aplicado = 25.0
    if ifr_14 is not None:
        # Platô construtivo em IFR [46..56] = 25 pts; >= 20 pts em [38..62]; cai suavemente no esticamento
        pts_ifr = _interp(ifr_14, (
            (18.5, 11.0), (28.0, 16.5), (38.0, 21.5), (46.0, 25.0), (56.0, 25.0),
            (62.0, 20.5), (68.0, 11.0), (72.0, 4.5), (85.0, 0.0),
        ))
        if d200_val_cp is not None and d200_val_cp < 0.0:
            if mm20_incl_pos and d200_val_cp >= -5.0:
                teto_ifr_raw = 20.0
            else:
                teto_ifr_raw = max(10.0, 20.0 + float(d200_val_cp))
            if rompimento_mm20_forte:
                teto_ifr_raw = max(teto_ifr_raw, 19.0)
            if pts_ifr > teto_ifr_raw:
                pts_ifr = teto_ifr_raw
                teto_ifr_aplicado = min(teto_ifr_aplicado, teto_ifr_raw)
    else:
        pts_ifr = 0.0  # IFR indisponível (N/D) não gera pontos

    tits_news_txt = " ".join(_norm_txt(str(nt.get("titulo") or "")) for nt in (d.get("noticias_itens") or [])[:10])
    tem_follow_on_news = bool(re.search(r"follow-on|oferta (?:publica|subsequente)|block trade", tits_news_txt))

    trava_vol_dist = False
    intensidade_dist = 0.0
    if razao_volume is not None and ret_5d_pct is not None and ifr_14 is not None:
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

        topo_vol = 17.5 if ret_5d_pct is None else _interp(ret_5d_pct, ((-1.0, 9.0), (1.0, 17.5)))
        pts_vol = _interp(razao_volume, ((0.35, 2.5), (0.85, 6.5), (1.1, 11.5), (1.4, topo_vol)))
        if razao_volume >= 2.0 and tem_follow_on_news:
            pts_vol = min(pts_vol, 8.5)
        pts_vol = pts_vol * (1.0 - intensidade_dist) + 3.0 * intensidade_dist
    else:
        pts_vol = 0.0  # volume indisponível (N/D) não gera pontos
    if intensidade_dist > 0.0 and pts_ifr > 14.0:
        pts_ifr = 14.0 + (pts_ifr - 14.0) * (1.0 - 0.35 * intensidade_dist)

    if forca_rel_ibov is not None:
        rs_v = float(forca_rel_ibov)
        if rs_v <= -10.0:
            pts_ibov = 1.5
        elif rs_v < 0.0:
            pts_ibov = 1.5 + ((rs_v + 10.0) / 10.0) * 6.5
        elif rs_v <= 8.0:
            pts_ibov = 8.0 + (rs_v / 8.0) * 7.0
        elif rs_v <= 22.0:
            pts_ibov = 15.0 + ((rs_v - 8.0) / 14.0) * 2.5
        else:
            pts_ibov = max(13.0, 17.5 - (rs_v - 22.0) * 0.25)
    else:
        pts_ibov = 0.0  # força relativa vs IBOV indisponível (N/D) não gera pontos

    # Filtro de momento suavizado (sem degraus rígidos em -1% abaixo da MM200 nem tripla punição em recuos 5d)
    _abaixo_mm50_prof = bool(d50_val_cp is not None and d50_val_cp < -3.0)
    _abaixo_mm200_prof = bool(d200_val_cp is not None and d200_val_cp < -5.0)
    trava_momento_cp = False
    if _abaixo_mm50_prof and not rompimento_mm20_forte:
        _teto_m_ifr = 16.0 if mm20_incl_pos else 13.0
        if pts_ifr > _teto_m_ifr:
            pts_ifr = _teto_m_ifr
            teto_ifr_aplicado = min(teto_ifr_aplicado, _teto_m_ifr)
            trava_momento_cp = True
    if _abaixo_mm200_prof:
        _teto_200_med = 18.0 if (rompimento_mm20_forte or mm20_incl_pos) else 14.0
        if pts_medias > _teto_200_med:
            pts_medias = _teto_200_med
            trava_momento_cp = True

    # Notícias: sem coleta (ou com falha) NÃO é "neutro". Peso redistribuído entre os 85 pts técnicos.
    news_disponivel = bool(d.get("tem_news", True)) and not bool(d.get("news_indisponivel"))
    soma_tecnica_cp = pts_medias + pts_ifr + pts_vol + pts_ibov
    if news_disponivel:
        pts_news_cp = max(0.0, min(15.0, ((news_score + 10.0) / 20.0) * 15.0))
        score_cp_raw = soma_tecnica_cp + pts_news_cp
    else:
        pts_news_cp = 0.0
        score_cp_raw = soma_tecnica_cp / 0.85
    # Fator único de queda em 5d (sem tripla punição): 0.85 para -7%..-12%, 0.75 abaixo de -12%
    if ret_5d_pct is not None and float(ret_5d_pct) <= -12.0:
        fator_queda_5d_cp = 0.75
    elif ret_5d_pct is not None and float(ret_5d_pct) <= -7.0:
        fator_queda_5d_cp = 0.85
    else:
        fator_queda_5d_cp = 1.0
    score_cp_raw *= fator_queda_5d_cp
    score_cp = round(min(100.0, score_cp_raw), 1)
    if eh_value_trap or (marg_liq is not None and marg_liq < 0 and trilha != "FINANCEIRO"):
        score_cp = min(score_cp, 55.0)  # Crítico/ValueTrap não lidera o curto prazo

    # === 5.1) AJUSTE DE CONFIANÇA: cobertura de dados e liquidez suavizada (< R$ 1 MI/dia) ===
    _pl_cob_ok = (pl is not None) or (lpa is not None and float(lpa) <= 0.0) or (marg_liq is not None and float(marg_liq) < 0.0)
    _pvp_cob_ok = (pvp is not None) or (vpa is not None and float(vpa) <= 0.0)
    _pj_cob_ok = (pt_justo_consolidado is not None) or prejuizo_sem_valuation or vpa_invalido
    campos_cobertura = [
        True if _pl_cob_ok else None,
        True if _pvp_cob_ok else None,
        roe, lpa, vpa, ifr_14, mm200, razao_volume,
        True if _pj_cob_ok else None,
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
        if liq_v >= 1_000_000.0:
            fator_liquidez = 1.0
        elif liq_v >= 100_000.0:
            fator_liquidez = 0.78 + 0.22 * math.log10(liq_v / 100_000.0)
        elif liq_v >= 10_000.0:
            fator_liquidez = 0.70 + 0.08 * math.log10(liq_v / 10_000.0)
        else:
            fator_liquidez = 0.65
    fator_ajuste = fator_cobertura * fator_liquidez
    # Queda profunda frente à máxima de 52s (ajustada por retorno total/proventos): só aplica se drawdown real <= -55%
    fator_queda = 1.0
    _dist_52s_adj = d.get("dist_max_52s_adj_pct")
    _dist_52s_ref = float(_dist_52s_adj) if _dist_52s_adj is not None else dist_max_52s_pct
    if (not eh_value_trap) and (not split_susp) and _dist_52s_ref is not None and float(_dist_52s_ref) <= -55.0:
        fator_queda = _interp(_dist_52s_ref, ((-70.0, 0.85), (-55.0, 0.94)))
    cp_indisponivel = (ifr_14 is None)
    score_lp = round(score_lp * fator_ajuste * fator_queda, 1)
    score_cp = round(score_cp * fator_ajuste, 1)
    _eh_esticado_cp = (ifr_14 is not None and ifr_14 >= 70.0) or (
        ifr_14 is not None
        and preco_sobrepreco is not None and cot > 0.0 and cot > float(preco_sobrepreco)
        and ifr_14 >= 58.0
        and not (dist_max_52s_pct is not None and dist_max_52s_pct <= -10.0)
    )
    if _eh_esticado_cp:
        score_cp = min(score_cp, 62.0)
    if score_lp < 40.0:
        score_cp = round(score_cp * 0.85, 1)
    score_geral_bruto = (0.80 * score_lp) + (0.20 * score_cp)
    # Fundamento fraco limita o Geral; o limite se abre gradualmente entre LP 55 e 60
    score_geral = min(100.0, score_geral_bruto, score_lp + _interp(score_lp, ((55.0, 8.0), (60.0, 20.0))))
    if eh_value_trap:
        score_geral = min(score_geral, score_lp)
    if cp_indisponivel:
        score_geral = min(score_geral, score_lp * 0.90)
    score_geral = round(score_geral, 1)

    # === 6) ÁRVORE DE DECISÃO DOS VEREDITOS (SEQUÊNCIA EXATA E MONOTÔNICA) ===
    if (marg_liq is not None and marg_liq < 0) and trilha != "FINANCEIRO" and not prej_conflito:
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
    elif eh_value_trap and any("fragilidade operacional/caixa" in m for m in armadilha_motivos):
        veredito = "🔴 Crítico (Fragilidade Operacional/Caixa)"
    elif alav_dpl_critica:
        veredito = "🔴 Crítico (Alavancagem Perigosa)"
    elif news_tem_rj:
        veredito = "🔴 Crítico (Risco de Falência/RJ)"
    elif split_susp:
        veredito = "🟠 Indeciso (Dados Atípicos: Verificar)"
    elif _eh_esticado_cp:
        veredito = "🟣 Esticado (Alerta Topo/Sobrepreço)"
    elif news_tem_opa:
        veredito = "🟠 Indeciso (Troca de Controle / OPA)"
    elif news_score <= -4.0 or news_tem_risco_cred:
        veredito = "🟠 Indeciso (Pressão de Notícias / Risco Crédito)"
    elif alertas_graves and score_geral >= 50.0 and score_lp >= 50.0:
        veredito = "🟠 Indeciso (Dados Atípicos: Verificar)"
    elif score_lp < 50.0 and (not cp_indisponivel) and score_cp >= 70.0:
        veredito = "🟠 Indeciso (Rali Sem Fundamento)"
    elif preco_sobrepreco is not None and cot > 0.0 and cot > float(preco_sobrepreco):
        veredito = "🟡 Regular (Acima do Valor Justo do Modelo)"
    elif cp_indisponivel:
        veredito = "🟡 Regular (Sem Cobertura Técnica)"
    elif (
        score_geral >= 74.0
        and score_lp >= 74.0
        and (score_cp >= 48.0 or (score_cp >= 44.0 and score_lp >= 82.0 and not trava_ifr_mm200))
        and not trava_ifr_mm200
        and not trava_vol_dist
        and news_score > -1.5
        and not news_resumo.startswith("🔴")
        and (
            n_metodos == 3
            or (
                n_metodos == 2
                and dispersao <= 2.2
                and (
                    ((eh_compounder or eh_fin_asset_light) and anos_hist >= MIN_ANOS_DIVIDENDOS)
                    or (bazin_no_tripe is None and ((fcf_yield is not None and float(fcf_yield) >= 5.0) or (roic is not None and float(roic) >= 12.0)))
                )
            )
        )
        and dispersao <= 3.5
        and ((roe is not None and roe >= 12.0) or (eh_utilities and roic is not None and roic >= 10.0))
        and (cresc_rec_5a is None or float(cresc_rec_5a) >= 0.0)
        and ms_consolidada is not None and ms_consolidada >= 10.0
        and pt_justo_consolidado is not None and (
            (preco_teto_modelo is not None and cot <= float(preco_teto_modelo))
            or cot <= 0.90 * float(pt_justo_consolidado)
        )
    ):
        veredito = "🟢 Excelente (Forte Atratividade)"
    elif score_lp >= 74.0 and (score_cp < 40.0 or (trava_ifr_mm200 and score_cp < 48.0)):
        veredito = "🔵 Bom (Acumular / Aguardar Timing)"
    elif score_geral >= 60.0 and score_lp >= 60.0:
        if pvp is not None and 0.0 < pvp <= 0.95 and roe is not None and roe >= 10.0 and pvp <= (roe / 14.0):
            veredito = "🔵 Bom (Desconto Patrimonial Real)"
        elif dy_rec >= 7.5:
            veredito = "🔵 Bom (Foco em Renda Passiva)"
        elif roe is not None and roe >= 16.0 and roic is not None and roic >= 12.0:
            veredito = "🔵 Bom (Empresa de Alta Eficiência)"
        else:
            veredito = "🔵 Bom (Retorno Equilibrado)"
    elif score_lp < 45.0 or (ms_consolidada is not None and ms_consolidada < -35.0 and (roe is None or roe < 8.0)):
        veredito = "⚪ Fraco (Sem Margem / Baixo Retorno)"
    else:
        veredito = "🟡 Regular (Aguardar Melhor Ponto)"

    liquidez_insuficiente_selo = False
    if (veredito.startswith("🟢 Excelente") or veredito.startswith("🔵 Bom")) and liq_raw is not None and float(liq_raw) < 2_000_000.0:
        veredito = "🟡 Regular (Liquidez Insuficiente para Selo)"
        liquidez_insuficiente_selo = True

    # Faixas estritamente disjuntas por selo: garante monotonicidade 100% entre Excelente > Bom > Indeciso > Regular/Esticado > Fraco > Crítico
    if veredito.startswith("🟢 Excelente"):
        score_geral = 76.0 + (max(0.0, min(score_geral, 100.0) - 74.0) / 26.0) * 23.0
    elif veredito.startswith("🔵 Bom (Acumular"):
        score_geral = 63.0 + (max(0.0, min(score_lp, 95.0) - 70.0) / 25.0) * 2.9
    elif veredito.startswith("🔵 Bom"):
        score_geral = 66.0 + (max(0.0, min(score_geral, 88.0) - 60.0) / 28.0) * 9.9
    elif veredito.startswith("🟠 Indeciso"):
        score_geral = 54.0 + (max(0.0, min(score_geral, 85.0)) / 85.0) * 8.9
    elif veredito.startswith("🟡 Regular"):
        score_geral = 42.0 + (max(0.0, min(score_geral, 85.0)) / 85.0) * 11.9
    elif veredito.startswith("🟣 Esticado"):
        score_geral = 42.0 + (max(0.0, min(score_geral, 85.0)) / 85.0) * 10.9
    elif veredito.startswith("⚪ Fraco"):
        score_geral = 28.0 + (max(0.0, min(score_geral, 65.0)) / 65.0) * 13.9
    elif veredito.startswith("🔴 Crítico"):
        score_geral = (max(0.0, min(score_geral, 50.0)) / 50.0) * 27.9
    score_geral = round(score_geral, 1)

    # === 7) MOTIVOS EXPLICATIVOS ===
    motivos = []
    if liquidez_insuficiente_selo:
        motivos.append("liquidez < R$ 2 MI/dia: selo Bom/Excelente não concedido")
    if ebitda_distorcido:
        motivos.append("EBITDA_DISTORCIDO: Dív.Líq/EBITDA incompatível com Dív.Bruta/PL; trava e múltiplos de EBITDA ignorados")
    if fator_queda < 1.0:
        motivos.append(
            f"Score LP ×{fmt_num(fator_queda, 2)}: ação {fmt_num(abs(float(dist_max_52s_pct)), 0)}% abaixo da máxima de 52s "
            "(deterioração que os balanços ainda podem não refletir)"
        )
    if fator_ajuste < 0.97:
        motivos.append(f"ajuste de confiança ×{fmt_num(fator_ajuste, 2)} (cobertura de dados {fmt_num(cobertura_dados * 100.0, 0)}% / liquidez)")
    if eh_value_trap:
        _obs_teto_vt = " (teto LP 50)" if lp_soma_raw > 50.0 else ""
        motivos.append(f"⚠️ Trava Anti-Armadilha{_obs_teto_vt}: {', '.join(armadilha_motivos)}")
    if ms_consolidada is not None:
        if ms_consolidada >= 20:
            motivos.append(f"forte desconto consolidado ({ms_consolidada:+.1f}%)")
        elif ms_consolidada > 0:
            motivos.append(f"margem de segurança consolidada positiva ({ms_consolidada:+.1f}%)")
        elif pt_justo_consolidado and pt_justo_consolidado > 0 and cot > 0:
            premio_justo_pct = ((cot / float(pt_justo_consolidado)) - 1.0) * 100.0
            motivos.append(f"negociada {fmt_num(premio_justo_pct, 1)}% acima do preço justo consolidado")
        else:
            motivos.append(f"negociada acima do preço justo consolidado ({ms_consolidada:+.1f}%)")
    if alertas_graves:
        motivos.append(f"⚠️ verificar antes de decidir: {'; '.join(alertas_graves)}")
    if dispersao > 5.0:
        motivos.append(f"métodos de preço justo divergem {fmt_num(dispersao, 1)}x entre si (baixa confiança)")
    if teto_lp_instavel is not None and teto_lp_instavel > 80.0:
        motivos.append(f"Score LP com redução gradual: métodos de preço justo divergem {fmt_num(dispersao, 1)}x")
    elif teto_lp_instavel is not None:
        motivos.append(f"Score LP limitado a {fmt_num(teto_lp_instavel, 0)} pts (valuation instável, ROE < 5% ou múltiplos alertas graves)")
    if graham is not None and graham_no_tripe is None and motivo_graham_excl:
        motivos.append(f"Graham fora do preço justo: {motivo_graham_excl}")
    if not historico_div_ok and dy_12m > 0.0:
        motivos.append(f"menos de {MIN_ANOS_DIVIDENDOS} anos de dividendos: Bazin fora do preço justo")
    if n_metodos == 1:
        motivos.append("cobertura limitada (apenas 1 método independente)")
    elif n_metodos == 2:
        motivos.append("cobertura parcial (2 métodos independentes)")
    if dy_12m <= 0.0 and dpa_med_5a <= 0.0 and anos_hist <= 0:
        motivos.append("sem histórico de dividendos (DY 0%)")
    elif eh_provento_extra or dy_12m > 18.0:
        motivos.append(f"DY extraordinário/não recorrente ({fmt_num(dy_12m, 1)}%; recorrente est. {fmt_num(dy_rec, 1)}%)")
    elif dy_rec >= 7.5:
        motivos.append(f"DY recorrente atrativo ({fmt_num(dy_rec, 1)}%)")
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
        elif 38.0 <= ifr_14 <= 56.0:
            motivos.append(f"IFR em ponto técnico atrativo ({fmt_num(ifr_14, 1)})")
        elif ifr_14 >= 70.0:
            motivos.append(f"IFR sobrecomprado ({fmt_num(ifr_14, 1)})")
    if fator_queda_5d_cp < 1.0 and ret_5d_pct is not None:
        motivos.append(f"CP ×{fmt_num(fator_queda_5d_cp, 2)} por queda aguda em 5d ({fmt_num(float(ret_5d_pct), 1)}%)")
    if atr_pct is not None and float(atr_pct) > 6.0:
        motivos.append(f"volatilidade elevada (ATR 14d de {fmt_num(float(atr_pct), 1)}%)")
    if dist_mm200_pct is not None and float(dist_mm200_pct) > 25.0:
        motivos.append(f"Trava Esticamento no CP: preço {fmt_num(float(dist_mm200_pct), 1)}% acima da MM200 reduz os pontos de Médias")
    if trava_momento_cp:
        motivos.append("Trava de momento no CP: papel abaixo da MM50/MM200 limita IFR/Médias")
    if d.get("news_indisponivel") or not d.get("tem_news", True):
        motivos.append("⚠️ notícias não verificadas (coleta indisponível): risco de RJ e fatos recentes não avaliados; CP calculado só com indicadores técnicos")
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
            "teto_ifr_aplicado": round(teto_ifr_aplicado, 1),
            "fator_queda_5d_cp": fator_queda_5d_cp,
            "ebitda_distorcido": ebitda_distorcido,
            "trava_vol_dist": trava_vol_dist,
            "fator_confianca": round(fator_confianca, 3),
            "fator_cobertura": round(fator_cobertura, 3),
            "fator_liquidez": round(fator_liquidez, 3),
            "fator_queda": round(fator_queda, 3),
            "n_metodos": n_metodos,
            "dispersao": round(dispersao, 1),
            "dy_recorrente": round(dy_rec, 2),
            "fator_alerta": fator_alerta,
            "pts_ms": round(pts_ms, 1),
            "pts_mult": round(pts_mult, 1),
            "pts_div": round(pts_div, 1),
            "ms_bruta": round(ms_bruta, 1) if ms_bruta is not None else None,
            "graham_fora_tripe": bool(graham is not None and graham_no_tripe is None),
            "motivo_graham_excl": motivo_graham_excl,
            "rotulo_slot_graham": rotulo_slot_graham,
            "prejuizo_sem_valuation": prejuizo_sem_valuation,
            "trava_momento_cp": trava_momento_cp,
            "news_disponivel": news_disponivel,
            "teto_lp_instavel": round(teto_lp_instavel, 1) if teto_lp_instavel is not None else None,
            "metodos_precos": {"bazin": bazin_no_tripe, "graham": graham_no_tripe, "mult_justo": pt_mult_no_tripe},
            "payout_12m": (dpa_12m_v / float(lpa)) if (lpa is not None and float(lpa) > 0.0) else None,
            "n_alertas": len(alertas_graves),
            "fator_roe_val": round(fator_roe_val, 2),
            "lp_bruto": round(lp_soma_raw, 1),
            "lp_pos_teto": round(lp_pos_teto, 1),
            "cp_indisponivel": cp_indisponivel,
        },
    }


def montar_item_completo(a: dict, ctx: dict) -> dict:
    dados_yf = ctx.get("dados_yf") or {}
    dados_yf_leve = ctx.get("dados_yf_leve") or {}
    dados_news = ctx.get("dados_news") or {}
    dados_i10 = ctx.get("dados_i10") or {}
    nomes_cvm_mapa = ctx.get("nomes_cvm_mapa") or {}
    mapa_nomes_fund_extra = ctx.get("mapa_nomes_fund_extra") or {}
    _mapa_tk_cnpj_div = ctx.get("mapa_tk_cnpj_div") or {}
    _best_div_por_emp = ctx.get("best_div_por_emp") or {}
    mapa_setores_ativos = ctx.get("mapa_setores_ativos") or {}
    mapa_fin_seg = ctx.get("mapa_fin_seg") or {}
    yield_bazin_din = float(ctx["yield_bazin_din"]) if ctx.get("yield_bazin_din") is not None else 0.06
    holdings_puras_ctrl = ctx.get("holdings_puras_ctrl", _HOLDINGS_PURAS_CTRL)
    setor_curto = ctx.get("setor_curto", SETOR_CURTO)
    transmissoras_b3 = ctx.get("transmissoras_b3", TRANSMISSORAS_B3)
    todos_ativos_mapa_raw = ctx.get("todos_ativos_mapa_raw") or {}
    get_fund_det_fn = ctx.get("get_fund_det_fn")
    dados_fund_det = ctx.get("dados_fund_det") or {}
    ibov_ret_30d_global = ctx.get("ibov_ret_30d")
    rankear_tickers = ctx.get("rankear_tickers") or set()
    tem_news_cache_fn = ctx.get("tem_news_cache_fn")
    _sem_nw_set = ctx.get("rankear_sem_news_tickers") or set()
    scores_preliminares = ctx.get("scores_preliminares") or {}
    min_anos_dividendos = int(ctx.get("min_anos_dividendos", MIN_ANOS_DIVIDENDOS))
    agora_ts = ctx.get("agora_ts")
    if agora_ts is None:
        agora_ts = time.time()
    var_i10_valida_fn = ctx.get("var_i10_valida_fn") or _var_i10_valida

    t = a["ticker"]
    yf_info = dados_yf.get(t) or dados_yf_leve.get(t, {})
    news_info = dados_news.get(t, {})
    i10_info = dados_i10.get(t, {})
    cot, _consenso_br_cot = _escolher_cotacao(
        yf_info.get("cotacao_yf"), i10_info.get("cotacao_i10"), a.get("cotacao")
    )
    cot = cot or 0.0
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
    split_suspeito = bool(_consenso_br_cot)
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
    # Reconciliação estrita (1,6x) de LPA/VPA entre I10 e Fundamentus + proteção BDR (32/33/34/35)
    _eh_bdr_t = t.endswith(("32", "33", "34", "35"))
    _lpa_f = a.get("lpa")
    _vpa_f = a.get("vpa")
    if lpa_i10 is not None and _lpa_f not in (None, 0):
        _r_lpa = abs(float(lpa_i10) / float(_lpa_f))
        if (float(lpa_i10) * float(_lpa_f) <= 0) or _r_lpa > 1.6 or _r_lpa < (1.0 / 1.6):
            lpa_i10 = None
    if vpa_i10 is not None and _vpa_f not in (None, 0):
        _r_vpa = abs(float(vpa_i10) / float(_vpa_f))
        if (float(vpa_i10) * float(_vpa_f) <= 0) or _r_vpa > 1.6 or _r_vpa < (1.0 / 1.6):
            vpa_i10 = None
    if _eh_bdr_t and cot > 0 and _vpa_f not in (None, 0) and vpa_i10 not in (None, 0):
        if (cot / float(vpa_i10)) > 10.0 and (cot / float(_vpa_f)) <= 8.0:
            vpa_i10 = None
            lpa_i10 = None

    lpa = lpa_i10 if lpa_i10 is not None else (_lpa_f if _lpa_f is not None else yf_info.get("lpa_yf"))
    vpa = vpa_i10 if vpa_i10 is not None else (_vpa_f if _vpa_f is not None else yf_info.get("vpa_yf"))
    roe_yf_val = yf_info.get("roe_yf")
    if roe_i10 is not None and abs(float(roe_i10)) > 100.0 and any(x is not None and abs(float(x)) <= 65.0 for x in (a.get("roe"), roe_yf_val)):
        roe_i10 = None
    roe = _reconciliar_roe(roe_i10, a.get("roe"), roe_yf_val, lpa, vpa)
    roe_divergente_fontes = bool(
        roe_i10 is not None and a.get("roe") is not None
        and (abs(float(roe_i10) - float(a["roe"])) > 10.0 or (float(roe_i10) * float(a["roe"]) < 0))
    )
    # Proteção cruzada: ROE/LPA ≤ 0 isolado (Fundamentus stale) contra I10/Yahoo positivos e fundamentos saudáveis (ex.: TIMS3)
    roe_fontes_corrigido = False
    _roes_pos = [
        float(x) for x in (roe_i10, roe_yf_val)
        if x is not None and 5.0 < float(x) <= 150.0
    ]
    _dy_chk = float(a.get("dy_12m") or 0.0)
    _pvp_f = a.get("pvp")
    if (
        _roes_pos
        and ((roe is not None and float(roe) <= 0.0) or (lpa is not None and float(lpa) <= 0.0))
        and _dy_chk > 2.0
        and _pvp_f is not None and float(_pvp_f) > 0.5
    ):
        roe = min(_roes_pos)
        _lpa_yf_chk = yf_info.get("lpa_yf")
        if lpa is not None and float(lpa) <= 0.0 and _lpa_yf_chk is not None and float(_lpa_yf_chk) > 0.0:
            lpa = float(_lpa_yf_chk)
        roe_fontes_corrigido = True
        roe_divergente_fontes = True

    # Guarda contra duplo negativo (-Lucro / -PL > 0) e ROE explosivo com patrimônio mínimo
    if (vpa is not None and float(vpa) <= 0.0) or (lpa is not None and float(lpa) <= 0.0):
        if roe is not None and float(roe) > 0.0:
            roe = None
    _roe_lv_bdr = (float(lpa) / float(vpa) * 100.0) if (lpa is not None and vpa is not None and float(vpa) > 0.0) else None
    if _eh_bdr_t and roe is not None and float(roe) > 60.0 and cot > 0 and vpa not in (None, 0) and (cot / float(vpa)) > 8.0:
        if _roe_lv_bdr is None or float(roe) > 100.0 or abs(float(roe) - _roe_lv_bdr) > 20.0:
            roe = None  # paridade USD/BRL não validada entre LPA/VPA e cotação
            roe_divergente_fontes = True
    if _eh_bdr_t and roe is None and _roe_lv_bdr is not None and 0.0 < _roe_lv_bdr <= 100.0:
        _pl_bdr_c = (cot / float(lpa)) if (cot > 0 and lpa and float(lpa) > 0) else a.get("pl")
        _pvp_bdr_c = (cot / float(vpa)) if (cot > 0 and vpa and float(vpa) > 0) else a.get("pvp")
        if _pl_bdr_c and _pvp_bdr_c and float(_pl_bdr_c) > 0 and float(_pvp_bdr_c) > 0:
            _roe_mult_bdr = (float(_pvp_bdr_c) / float(_pl_bdr_c)) * 100.0
            if abs(_roe_lv_bdr - _roe_mult_bdr) <= max(5.0, abs(_roe_lv_bdr) * 0.25):
                roe = _roe_lv_bdr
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

    pl_residual = False
    if pvp is not None and vpa is not None and cot > 0 and 0.0 < float(vpa) < 0.05 * cot and (
        roe is None or float(roe) <= 0.0 or float(pvp) > 50.0
    ):
        pvp = None  # PL residual: P/VP sem sentido econômico
        pl_residual = True

    if split_suspeito:
        pl = None
        pvp = None

    dy_fund = float(a.get("dy_12m") or 0.0)
    dpa_confiavel = (cot * (dy_fund / 100.0)) if (cot > 0 and dy_fund > 0) else 0.0

    dpa_12m_yf_chk = yf_info.get("dpa_12m_yf")
    if dy_i10 is not None and dy_i10 > 0 and cot > 0 and cot_i10 and cot_i10 > 0:
        dpa_12m = float(cot_i10) * (float(dy_i10) / 100.0)
        dy_12m = (dpa_12m / cot) * 100.0
        # Fontes divergentes: prefere o Fundamentus quando o Investidor10 mostra DY muito maior
        if dy_fund > 0.0 and dy_12m > dy_fund * 1.40:
            dpa_12m = dpa_confiavel
            dy_12m = dy_fund
        elif dy_fund <= 0.0 and dy_12m > 5.0:
            # Quando Fundamentus diz DY=0%, só aceita I10 > 5% se o Yahoo confirmar dentro de +-35%
            dy_yf_chk = (float(dpa_12m_yf_chk) / cot * 100.0) if (dpa_12m_yf_chk is not None and cot > 0) else 0.0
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
            dy_yf_12m = (float(dpa_12m_yf_chk) / cot) * 100.0
            if dy_fund > 0:
                dpa_12m = dpa_confiavel if (abs(dy_yf_12m - dy_fund) / dy_fund > 0.40) else float(dpa_12m_yf_chk)
            else:
                dpa_12m = 0.0 if dy_yf_12m > 1.0 else float(dpa_12m_yf_chk)
        else:
            dpa_12m = dpa_confiavel if dpa_confiavel > 0 else float(a.get("dpa_12m") or 0.0)
        dy_12m = (dpa_12m / cot) * 100.0 if (dpa_12m and cot > 0) else dy_fund

    dpa_med_6a = yf_info.get("dpa_med_6a")
    anos_hist = yf_info.get("anos_hist", 0)
    # Herança de histórico de dividendos entre classes da mesma empresa (ex.: CYRE4 <- CYRE3, PINE3 <- PINE4, BMEB3 <- BMEB4)
    emp_div_k = _mapa_tk_cnpj_div.get(t) or t[:4]
    ref_div_emp = _best_div_por_emp.get(emp_div_k)
    if anos_hist < min_anos_dividendos and ref_div_emp is not None and cot > 0.0:
        _, ref_dy, ref_anos, ref_dpa6, ref_cot = ref_div_emp
        if ref_anos >= min_anos_dividendos and ref_dy > 0.0 and ref_cot > 0.0:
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
    # BAZIN_PICO: dividendo 12m > 2x a mediana histórica é extraordinário; base = mediana (sem multiplicador) limitada a 75% do lucro recorrente
    bazin_pico = bool(dpa_12m and dpa_med_6a and float(dpa_med_6a) > 0.0 and float(dpa_12m) > 2.0 * float(dpa_med_6a))
    if bazin_pico:
        dpa_base = float(dpa_med_6a)
        if lpa is not None and float(lpa) > 0.0:
            dpa_base = min(dpa_base, float(lpa) * 0.75)
    # Expurgo de lucro não recorrente (Marg.Líq > 80%, Marg.Líq > 1,35×Marg.EBIT ou ROIC ≤ 2% com ROE > 15%) antes de travar dividendo sustentável
    _ml_div_chk = i10_info.get("marg_liq_i10") if i10_info.get("marg_liq_i10") is not None else a.get("marg_liq")
    _meb_div_chk = i10_info.get("marg_ebit_i10") if i10_info.get("marg_ebit_i10") is not None else a.get("marg_ebit")
    _roic_div_chk = i10_info.get("roic_i10") if i10_info.get("roic_i10") is not None else a.get("roic")
    _dbp_div_chk = i10_info.get("div_brut_patrim_i10") if i10_info.get("div_brut_patrim_i10") is not None else a.get("div_brut_patrim")
    _cx_liq_div_chk = (_dbp_div_chk is not None and float(_dbp_div_chk) <= 0.25 and _ml_div_chk is not None and float(_ml_div_chk) <= 35.0)
    if lpa is not None and float(lpa) > 0.0 and trilha_div_chk != "FINANCEIRO":
        if _ml_div_chk is not None and float(_ml_div_chk) > 80.0:
            _lpa_sust = float(lpa) * min(1.0, 60.0 / float(_ml_div_chk))
        elif (
            not _cx_liq_div_chk
            and _ml_div_chk is not None and float(_ml_div_chk) > 25.0
            and _meb_div_chk is not None and float(_meb_div_chk) > 0.0
            and float(_ml_div_chk) > float(_meb_div_chk) * 1.35
        ):
            _lpa_sust = min(float(lpa), max(float(lpa) * (float(_meb_div_chk) / float(_ml_div_chk)) * 0.75, 0.01))
        elif _roic_div_chk is not None and float(_roic_div_chk) <= 2.0 and roe is not None and float(roe) > 15.0:
            _lpa_sust = float(lpa) * 0.40
        else:
            _lpa_sust = lpa
    else:
        _lpa_sust = lpa
    if _lpa_sust is not None and float(_lpa_sust) > 0.0 and trilha_div_chk != "COMMODITIES_CICLICAS":
        if (dpa_12m and float(dpa_12m) > float(_lpa_sust)) or (_ml_div_chk is not None and float(_ml_div_chk) > 80.0):
            dpa_base = min(dpa_base, float(_lpa_sust) * 0.85)
        elif dpa_base > float(_lpa_sust):
            dpa_base = float(_lpa_sust)

    dy_ref_proj = dy_12m if dy_12m > 0 else dy_fund
    dpa_ref_proj = dpa_base if dpa_base > 0 else (dpa_12m if dpa_12m > 0 else dpa_confiavel)
    if (lpa is not None and float(lpa) <= 0.0) or (roe is not None and float(roe) <= 0.0):
        dpa_proj = None
    else:
        if lpa is not None and float(lpa) > 0.0 and dpa_ref_proj > float(lpa) and trilha_div_chk != "COMMODITIES_CICLICAS":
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
        if dpa_proj is not None and lpa is not None and float(lpa) > 0.0 and float(dpa_proj) > float(lpa) and trilha_div_chk != "COMMODITIES_CICLICAS":
            dpa_proj = float(lpa)

    # Bazin Dinâmico (Yield exigido entre 6% e 7,5%)
    pt_med = (dpa_med_6a / yield_bazin_din) if (dpa_med_6a and dpa_med_6a > 0) else None
    pt_proj = (dpa_proj / yield_bazin_din) if (dpa_proj and dpa_proj > 0) else None
    pt_bazin = (dpa_base / yield_bazin_din) if dpa_base > 0 else None

    _hold_cfg = holdings_puras_ctrl.get(t)
    eh_holding_pura = _hold_cfg is not None
    _ctrl_tk_h, _desc_hold_h = _hold_cfg if _hold_cfg else ("", 1.0)
    setor_oficial_t = mapa_setores_ativos.get(t, "") or mapa_fin_seg.get(t, "")
    if eh_holding_pura:
        _set_ctrl = mapa_setores_ativos.get(_ctrl_tk_h, "") or mapa_fin_seg.get(_ctrl_tk_h, "")
        if _set_ctrl:
            setor_oficial_t = _set_ctrl
    setor_exib_t = setor_curto.get(setor_oficial_t, setor_oficial_t)
    trilha_t = mapear_trilha(setor_oficial_t, ticker=t)
    if (not eh_holding_pura and t in mapa_fin_seg) or (eh_holding_pura and _ctrl_tk_h in mapa_fin_seg):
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

    # Holdings puras (GOAU4<-GGBR4, ITSA4<-ITUB4, BRAP4<-VALE3): herdam múltiplos operacionais da controlada
    _ctrl_pvp_h = None
    if eh_holding_pura and _ctrl_tk_h in todos_ativos_mapa_raw:
        _ctrl_a = todos_ativos_mapa_raw[_ctrl_tk_h]
        _ctrl_i10 = dados_i10.get(_ctrl_tk_h) or {}
        _ctrl_yf = dados_yf.get(_ctrl_tk_h) or dados_yf_leve.get(_ctrl_tk_h) or {}
        _ctrl_pvp_h = _ctrl_i10.get("pvp_i10") or _ctrl_a.get("pvp")
        for _kc, _ki in (("ev_ebitda", "ev_ebitda_i10"), ("ev_ebit", "ev_ebit_i10"), ("roic", "roic_i10"), ("marg_ebit", "marg_ebit_i10"), ("marg_bruta", "marg_bruta_i10")):
            _vc = _ctrl_i10.get(_ki) if _ctrl_i10.get(_ki) is not None else _ctrl_a.get(_kc)
            if _vc is not None:
                a_merged[_kc] = _vc
        ev_eb_val = a_merged.get("ev_ebitda")
        marg_bruta = a_merged.get("marg_bruta") if a_merged.get("marg_bruta") is not None else _ctrl_yf.get("marg_bruta_yf")
        if _ctrl_yf.get("fcf_yield_yf") is not None:
            fcf_yield_v = _ctrl_yf.get("fcf_yield_yf")
        if _ctrl_i10.get("div_liq_ebitda_i10") is not None or _ctrl_yf.get("div_liq_ebitda_yf") is not None:
            div_liq_ebitda = _ctrl_i10.get("div_liq_ebitda_i10") if _ctrl_i10.get("div_liq_ebitda_i10") is not None else _ctrl_yf.get("div_liq_ebitda_yf")
        if _ctrl_yf.get("div_liq_mktcap_ratio") is not None:
            div_liq_mkt_ratio = _ctrl_yf.get("div_liq_mktcap_ratio")
        if _ctrl_a.get("roe") is not None and (roe is None or abs(float(roe) - float(_ctrl_i10.get("roe_i10") or _ctrl_a["roe"])) > 4.0):
            _roe_ctrl = _ctrl_i10.get("roe_i10") if _ctrl_i10.get("roe_i10") is not None else _ctrl_a.get("roe")
            if _roe_ctrl is not None:
                roe = float(_roe_ctrl)

    if (not eh_banco_seg) and (not eh_holding_pura) and (div_liq_ebitda is None or div_liq_mkt_ratio is None):
        _det_fd_c = get_fund_det_fn(t) if callable(get_fund_det_fn) else dados_fund_det.get(t)
        if _det_fd_c:
            _vm_c = parse_br_num(_det_fd_c.get("Valor de mercado"))
            _vf_c = parse_br_num(_det_fd_c.get("Valor da firma"))
            _ev_eb_c = parse_br_num(_det_fd_c.get("EV / EBITDA")) or ev_eb_val
            _dl_c = parse_br_num(_det_fd_c.get("Dív. Líquida"))
            if _dl_c is None and _vf_c is not None and _vm_c is not None:
                _dl_c = _vf_c - _vm_c
            if div_liq_ebitda is None and _dl_c is not None and _ev_eb_c and _ev_eb_c > 0 and _vf_c and _vf_c > 0:
                _ebitda_c = _vf_c / _ev_eb_c
                if _ebitda_c > 0:
                    div_liq_ebitda = _dl_c / _ebitda_c
            if div_liq_mkt_ratio is None and _dl_c is not None and _vm_c and _vm_c > 0:
                div_liq_mkt_ratio = _dl_c / _vm_c

    # Identidade matemática obrigatória: EV/EBITDA > Dív.Líq/EBITDA (quando MarketCap > 0)
    ebitda_inconsistente = False
    if (not eh_banco_seg) and div_liq_ebitda is not None and ev_eb_val is not None and float(ev_eb_val) > 0.0 and float(div_liq_ebitda) > 0.0:
        if float(ev_eb_val) < float(div_liq_ebitda) * 0.98:
            _reconc_ok = False
            if div_liq_mkt_ratio is not None and (1.0 + float(div_liq_mkt_ratio)) > 0.05:
                _dl_eb_rec = float(ev_eb_val) * (float(div_liq_mkt_ratio) / (1.0 + float(div_liq_mkt_ratio)))
                if _dl_eb_rec < float(ev_eb_val) * 0.99:
                    div_liq_ebitda = _dl_eb_rec
                    _reconc_ok = True
            if not _reconc_ok:
                div_liq_ebitda = None
                ebitda_inconsistente = True

    _tk4_mt = t[:4].upper()
    _set_norm_mt = _norm_txt(setor_oficial_t)
    eh_properties_shopping = (_tk4_mt in _PROPERTIES_SHOPPINGS_RAIZ) or ("exploracao de imoveis" in _set_norm_mt and _tk4_mt not in _REAL_ESTATE_CONSTR_RAIZ)
    eh_incorporadora = (trilha_t == "REAL_ESTATE") and (not eh_properties_shopping)
    eh_fin_asset_light = (_tk4_mt in _FINANCEIRO_ASSET_LIGHT_RAIZ) or ("segur" in _set_norm_mt or "previd" in _set_norm_mt or "servicos financeiros" in _set_norm_mt)

    # Lucro inflado por ganho não recorrente, equivalência/não-caixa (CPC 28 em Real Estate) ou desinvestimento é atenuado no Valuation
    ml_val_chk = a_merged.get("marg_liq")
    meb_val_chk = a_merged.get("marg_ebit")
    _dbp_mt = a_merged.get("div_brut_patrim")
    _roic_mt = a_merged.get("roic")
    _cx_liq_lv = (_dbp_mt is not None and float(_dbp_mt) <= 0.25 and ml_val_chk is not None and float(ml_val_chk) <= 35.0)
    if lpa is not None and float(lpa) > 0.0 and not eh_banco_seg:
        if ml_val_chk is not None and float(ml_val_chk) > 80.0:
            lpa_val = float(lpa) * min(1.0, 60.0 / float(ml_val_chk))
        elif (
            not _cx_liq_lv
            and ml_val_chk is not None and float(ml_val_chk) > 25.0
            and meb_val_chk is not None and float(meb_val_chk) > 0.0
            and float(ml_val_chk) > float(meb_val_chk) * 1.35
        ):
            lpa_val = min(float(lpa), max(float(lpa) * (float(meb_val_chk) / float(ml_val_chk)) * 0.75, 0.01))
        elif _roic_mt is not None and float(_roic_mt) <= 2.0 and roe is not None and float(roe) > 15.0:
            lpa_val = float(lpa) * 0.40
        else:
            lpa_val = lpa
        if (not eh_holding_pura) and fcf_yield_v is not None and cot > 0.0:
            _ey_pct = (float(lpa) / cot) * 100.0
            if float(fcf_yield_v) > 0.0 and _ey_pct > float(fcf_yield_v) * 4.0 and float(roe or 0.0) >= 14.0:
                lpa_val = min(float(lpa_val), float(lpa) * 0.72)
            elif eh_incorporadora and ml_val_chk is not None and float(ml_val_chk) > 35.0 and float(fcf_yield_v) < 0.5 * _ey_pct:
                lpa_val = min(float(lpa_val), float(lpa) * 0.70)
    else:
        lpa_val = lpa
    if lpa_val is not None and float(lpa_val) > 0.0 and fcf_yield_v is not None and float(fcf_yield_v) >= 20.0:
        _tits_desinv = " ".join(_norm_txt(str(nt.get("titulo") or "")) for nt in (news_info.get("noticias") or [])[:10])
        if re.search(r"venda\s+de\s+participacao|vende\s+fatia|alienacao\s+de\s+ativos", _tits_desinv):
            lpa_val = min(float(lpa_val), float(lpa_val) * 0.78)
    if eh_ciclica and lpa_val is not None and float(lpa_val) > 0.0 and vpa is not None and float(vpa) > 0.0 and cot > 0.0:
        if (cot / float(lpa_val)) > 35.0 and ((fcf_yield_v is not None and float(fcf_yield_v) >= 6.0) or (ev_eb_val is not None and 0.0 < float(ev_eb_val) <= 6.0)):
            lpa_val = max(float(lpa_val), float(vpa) * 0.10)

    _cr_mt = a_merged.get("cresc_rec_5a")
    eh_compounder = bool(
        trilha_t == "GERAL_VAREJO_TECH_IND"
        and roe is not None and float(roe) >= 18.0
        and (_roic_mt is not None and float(_roic_mt) >= 15.0)
        and (_cr_mt is not None and float(_cr_mt) >= 10.0)
        and (cresc_lucro_5a is not None and float(cresc_lucro_5a) >= 10.0)
        and (float(cresc_lucro_5a) <= 2.5 * max(float(_cr_mt), 5.0))
        and (ml_val_chk is not None and float(ml_val_chk) >= 8.0)
        and (fcf_yield_v is None or float(fcf_yield_v) >= 2.0)
        and (_dbp_mt is not None and float(_dbp_mt) <= 1.0)
        and (div_liq_ebitda is None or float(div_liq_ebitda) <= 2.0)
    )
    ebit_com_equivalencia = bool(
        a_merged.get("marg_ebit") is not None and marg_bruta is not None
        and float(a_merged["marg_ebit"]) > float(marg_bruta) * 1.02
    )

    graham = calcular_graham(lpa_val, vpa, roe, eh_ciclica, eh_incorporadora=eh_incorporadora)
    pt_compounder = None
    if eh_compounder and lpa_val is not None and float(lpa_val) > 0.0:
        _roe_mod_cp = min(float(roe), 25.0)
        _g_mod_cp = min(max(0.0, float(cresc_lucro_5a)), 12.0)
        _pl_comp = max(11.0, min(18.0, 8.0 + 0.25 * _roe_mod_cp + 0.30 * _g_mod_cp))
        pt_compounder = float(lpa_val) * _pl_comp
        if graham is not None and float(graham) > 0 and cot > 0:
            pt_compounder = min(pt_compounder, 1.85 * max(float(graham), cot))
    pt_pvp_ciclico = None
    if eh_ciclica and vpa is not None and float(vpa) > 0.0:
        if roe is not None and _roic_mt is not None:
            _roe_cic_ref = 0.5 * float(roe) + 0.5 * max(float(_roic_mt), 8.0)
        else:
            _roe_cic_ref = max(float(roe or 0.0), float(_roic_mt or 0.0), 6.0)
        _pvp_cic = max(0.70, min(2.20, (_roe_cic_ref - 3.0) / 11.0))
        if eh_holding_pura and _ctrl_pvp_h and float(_ctrl_pvp_h) > 0 and cot > 0:
            pt_pvp_ciclico = cot * (_pvp_cic / float(_ctrl_pvp_h)) * max(_desc_hold_h, 0.85)
        else:
            pt_pvp_ciclico = float(vpa) * _pvp_cic

    def _calc_pt_ev_ebitda(mult_alvo_ev: float) -> float | None:
        if cot <= 0 or ev_eb_val is None or float(ev_eb_val) <= 0:
            return None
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
                pt_ev_calc = (mult_alvo_ev * ebitda_acao) - div_liq_acao
                if pt_ev_calc >= cot * 0.25:
                    return float(pt_ev_calc)
        elif div_liq_ebitda is None:
            return cot * (mult_alvo_ev / float(ev_eb_val))
        return None

    # Método C: Múltiplo Justo Operacional Setorial (ortogonal ao P/L em Compounders; holdings herdam da controlada)
    pt_mult_justo = None
    if eh_banco_seg:
        if eh_fin_asset_light and lpa_val is not None and float(lpa_val) > 0:
            _cresc_fal = float(cresc_lucro_5a) if cresc_lucro_5a is not None else float(_cr_mt or 5.0)
            _pl_fal = max(7.0, min(18.0, 8.0 + 0.12 * min(float(roe or 15.0), 28.0) + 0.25 * max(-5.0, min(15.0, _cresc_fal))))
            pt_mult_justo = float(lpa_val) * _pl_fal
        elif vpa is not None and float(vpa) > 0:
            pvp_justo_gordon = max(0.40, min(2.00, (float(roe) - 5.0) / 9.0)) if roe is not None else 1.0
            if eh_holding_pura and _ctrl_pvp_h and float(_ctrl_pvp_h) > 0 and cot > 0:
                pt_mult_justo = cot * (pvp_justo_gordon / float(_ctrl_pvp_h)) * max(_desc_hold_h, 0.85)
            else:
                pt_mult_justo = float(vpa) * pvp_justo_gordon
    elif eh_holding_pura:
        _pt_ev_hold = _calc_pt_ev_ebitda(4.5 if eh_ciclica else 7.0)
        if _pt_ev_hold is not None:
            pt_mult_justo = _pt_ev_hold * max(_desc_hold_h, 0.85)
        elif vpa is not None and float(vpa) > 0:
            _pvp_hold = max(0.55, min(1.50, (float(roe or 10.0) / 12.0))) * _desc_hold_h
            pt_mult_justo = float(vpa) * _pvp_hold
    elif trilha_t in ("CONCESSOES_UTILITIES", "COMMODITIES_CICLICAS"):
        mult_alvo = (9.0 if eh_transmissora else 7.0) if eh_utilities else 4.5
        pt_mult_justo = _calc_pt_ev_ebitda(mult_alvo)
        if pt_mult_justo is None and lpa_val is not None and float(lpa_val) > 0:
            f_roe_uc = max(0.50, min(1.0, float(roe) / 14.0)) if roe is not None else 1.0
            pl_alvo_uc = (10.0 if eh_utilities else 7.0) * f_roe_uc
            pt_mult_justo = float(lpa_val) * pl_alvo_uc
    elif eh_properties_shopping:
        # Properties com EBITDA distorcido não usa EV/EBITDA
        if div_liq_ebitda is not None and float(div_liq_ebitda) > 4.5 and _dbp_mt is not None and float(_dbp_mt) < 0.8:
            pt_mult_justo = float(vpa) * 0.85 if (vpa is not None and float(vpa) > 0) else None
        else:
            pt_mult_justo = _calc_pt_ev_ebitda(10.0)
            if pt_mult_justo is None and vpa is not None and float(vpa) > 0:
                pt_mult_justo = float(vpa) * 0.85
    elif eh_compounder:
        # Ortogonalidade estrita: Compounder usa P/L Justo no slot Graham, logo Múltiplo Justo usa EV/EBITDA ou FCF Yield (nunca P/L)
        mult_comp_ev = min(10.5, 7.5 + 0.12 * min(float(_roic_mt), 25.0))
        pt_mult_justo = _calc_pt_ev_ebitda(mult_comp_ev)
        if pt_mult_justo is None and fcf_yield_v is not None and float(fcf_yield_v) > 0.0 and cot > 0.0:
            pt_mult_justo = cot * (min(35.0, float(fcf_yield_v)) / 7.5)
    else:
        if lpa_val is not None and float(lpa_val) > 0:
            if cresc_lucro_5a is not None:
                cresc_peg = float(cresc_lucro_5a)
            elif a_merged.get("cresc_rec_5a") is not None:
                cresc_peg = float(a_merged["cresc_rec_5a"]) * 0.6
            else:
                cresc_peg = 5.0
            cresc_peg = max(-10.0, min(15.0, float(cresc_peg)))
            _roe_peg = min(float(roe), 22.0) if (eh_incorporadora and roe is not None) else roe
            f_roe_pl = max(0.50, min(1.0, float(_roe_peg) / 14.0)) if _roe_peg is not None else 1.0
            if trilha_t == "REAL_ESTATE":
                teto_pl_justo = 8.0 if eh_incorporadora else 12.0
            else:
                teto_pl_justo = 14.0
            pl_justo_peg = max(5.0, min(teto_pl_justo, (8.0 + (0.5 * cresc_peg)) * f_roe_pl))
            pt_mult_justo = float(lpa_val) * pl_justo_peg

    ret_30d_a = yf_info.get("ret_30d_pct")
    forca_rel_ibov_30d = (
        (ret_30d_a - ibov_ret_30d_global)
        if (ret_30d_a is not None and ibov_ret_30d_global is not None and abs(float(ret_30d_a)) <= 300.0)
        else None
    )

    _var_i10_val = var_i10_valida_fn(i10_info.get("var_dia_i10"), yf_info.get("var_dia_pct"))
    item = {
        **a_merged,
        "cotacao": cot, "nome": nome, "setor_nome": setor_exib_t, "setor_oficial": setor_oficial_t,
        "trilha": trilha_t, "eh_banco_seg": eh_banco_seg, "eh_utilities": eh_utilities,
        "eh_ciclica": eh_ciclica, "eh_transmissora": eh_transmissora,
        "eh_properties_shopping": eh_properties_shopping, "eh_fin_asset_light": eh_fin_asset_light,
        "eh_compounder": eh_compounder, "pt_compounder": pt_compounder, "pt_pvp_ciclico": pt_pvp_ciclico,
        "pl": pl, "pvp": pvp, "lpa": lpa, "vpa": vpa, "roe": roe,
        "split_suspeito": split_suspeito,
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
        "yield_exigido_bazin": yield_bazin_din * 100.0,
        "logo_i10": i10_info.get("logo_i10", ""),
        "var_dia_pct": (
            _var_i10_val
            if _var_i10_val is not None
            else yf_info.get("var_dia_pct")
        ),
        "var_dia_i10": _var_i10_val,
        "cotacao_i10": cot_i10,
        "ret_5d_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("ret_5d_pct"),
        "ret_30d_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else ret_30d_a,
        "forca_rel_ibov_30d": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else forca_rel_ibov_30d,
        "ifr_14": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("ifr_14"),
        "mm20": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("mm20"),
        "mm50": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("mm50"),
        "mm200": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("mm200"),
        "mm20_incl_pos": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("mm20_incl_pos"),
        "dist_mm20_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("dist_mm20_pct"),
        "dist_mm50_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("dist_mm50_pct"),
        "dist_mm200_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("dist_mm200_pct"),
        "dist_max_52s_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("dist_max_52s_pct"),
        "dist_max_52s_adj_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("dist_max_52s_adj_pct"),
        "dist_min_52s_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("dist_min_52s_pct"),
        "atr_pct": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("atr_pct"),
        "roe_divergente_fontes": roe_divergente_fontes,
        "roe_fontes_corrigido": roe_fontes_corrigido,
        "pl_residual": pl_residual,
        "bazin_pico": bazin_pico,
        "ebit_com_equivalencia": ebit_com_equivalencia,
        "razao_volume": None if (split_suspeito or (yf_info.get("dist_max_52s_pct") is not None and float(yf_info["dist_max_52s_pct"]) <= -95.0)) else yf_info.get("razao_volume"),
        "anos_divs_consec": yf_info.get("anos_divs_consec", 0),
        "meses_dividendos": yf_info.get("meses_dividendos", []),
        "news_score": news_info.get("news_score", 0.0),
        "news_resumo": news_info.get("news_resumo", "⚪ Neutro") if (t in dados_news) else "⚠️ Notícias indisponíveis (não coletadas)",
        "news_qtd_30d": news_info.get("qtd_30d", 0),
        "news_qtd_7d": news_info.get("qtd_7d", 0),
        "news_tem_rj": news_info.get("tem_rj", False),
        "news_tem_risco_credito": ("Alerta em Notícias" in str(news_info.get("news_resumo") or "")),
        "news_tem_opa": news_info.get("tem_opa_controle", False),
        "news_indisponivel": news_info.get("indisponivel", False),
        "top_noticia_neg": news_info.get("top_noticia_neg"),
        "top_noticia_pos": news_info.get("top_noticia_pos"),
        "noticias_itens": sorted(news_info.get("noticias") or [], key=lambda n_: (0 if float(n_.get("ts") or 0.0) >= (float(agora_ts) - 30 * 86400) else 1, -abs(float(n_.get("sentimento_pts") or 0.0)), -float(n_.get("ts") or 0.0))),
        "cot_fund": a.get("cotacao"),
        "cot_yf": yf_info.get("cotacao_yf"),
        "roe_fund": a.get("roe"),
        "roe_i10": roe_i10,
        "roe_yf": yf_info.get("roe_yf"),
        "pl_fund": a.get("pl"),
        "dy_fund": dy_fund,
        "dy_i10": dy_i10,
        "dpa_12m_yf": yf_info.get("dpa_12m_yf"),
        "fonte_yf": "completo" if (dados_yf.get(t) and not dados_yf[t].get("_erro_perm")) else ("leve" if dados_yf_leve.get(t) else "ausente"),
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
    _tem_nw_c = tem_news_cache_fn(t) if callable(tem_news_cache_fn) else (t in dados_news)
    item["_rankeado"] = (t in rankear_tickers) and (t in dados_yf) and (_tem_nw_c or (t in _sem_nw_set))
    pre = scores_preliminares.get(t)
    if pre and not item["_rankeado"]:
        for k_sc in ("score_geral", "score_lp", "score_cp"):
            item[f"_ord_{k_sc}"] = pre[k_sc]
    return item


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
    _cic_saud_lbl = eh_ciclica_fp and (r.get("div_liq_ebitda") is None or float(r.get("div_liq_ebitda")) <= 1.5) and (r.get("fcf_yield") is not None and float(r.get("fcf_yield")) > 0.0)
    if eh_ciclica_fp and not _cic_saud_lbl:
        regra_sp_lbl = "Preço Justo Consolidado: teto 75% / sobrepreço 105% (cíclica)"
    elif eh_ciclica_fp:
        regra_sp_lbl = "Preço Justo Consolidado: teto 85% / sobrepreço 115% (cíclica sólida)"
    else:
        regra_sp_lbl = "Preço Justo Consolidado: teto 85% / sobrepreço 115%"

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


def gerar_justificativa_detalhada(r: dict, modo: str = "score_geral", ctx: dict | None = None) -> str:
    min_anos_dividendos = int((ctx or {}).get("min_anos_dividendos", MIN_ANOS_DIVIDENDOS))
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
            _obs_lim_vt = " (score de longo prazo limitado a 50 pontos)" if float(detalhes.get("lp_bruto") or 0.0) > 50.0 else ""
            partes.append(
                f"⚠️ Atenção nos fundamentos: o ativo acionou a trava anti-armadilha{_obs_lim_vt} "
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

            _meb_diag = r.get("marg_ebit")
            _ml_anom = bool(
                (not eh_banco_seg)
                and marg_liq is not None
                and (marg_liq > 35.0 or (_meb_diag is not None and _meb_diag > 0.0 and marg_liq > _meb_diag * 1.15))
            )
            if (not eh_banco_seg) and marg_liq is not None and (marg_liq > 50.0 or (_ml_anom and (roic is None or roic <= 5.0))):
                if roic is not None and roic >= 9.0:
                    frase_rent += f", ROIC de {fmt_num(roic, 1)}%"
                elif roic is not None and roic <= 5.0:
                    frase_rent += f", ROIC comprimido de {fmt_num(roic, 1)}%"
                frase_rent += f", porém com margem líquida elevada de {fmt_num(marg_liq, 1)}% (checar possíveis efeitos não recorrentes ou equivalência patrimonial)"
            elif (not eh_banco_seg) and roic is not None and roic >= 12.0 and marg_liq is not None and marg_liq >= 10.0 and not _ml_anom:
                frase_rent += f", ROIC de {fmt_num(roic, 1)}% e margem líquida saudável de {fmt_num(marg_liq, 1)}%"
            elif (not eh_banco_seg) and roic is not None and roic >= 9.0:
                frase_rent += f" e ROIC operacional consistente de {fmt_num(roic, 1)}%"
            elif marg_liq is not None and marg_liq >= 10.0 and not (eh_banco_seg and marg_liq == 0.0):
                if (not eh_banco_seg) and ((roic is not None and roic <= 5.0) or _ml_anom):
                    if roic is not None and roic <= 5.0:
                        frase_rent += f", ROIC de {fmt_num(roic, 1)}%"
                    frase_rent += f" e margem líquida elevada de {fmt_num(marg_liq, 1)}% (checar recorrência)"
                else:
                    frase_rent += f" e margem líquida saudável de {fmt_num(marg_liq, 1)}%"
            elif marg_liq is not None and 0.0 < marg_liq < 5.0 and not eh_banco_seg:
                frase_rent += f", porém com margem líquida mais apertada ({fmt_num(marg_liq, 1)}%)"
            if (not eh_banco_seg) and r.get("ebit_com_equivalencia"):
                _mot_eq = "equivalência patrimonial/receita regulada" if r.get("trilha") == "CONCESSOES_UTILITIES" else "equivalência patrimonial, venda de ativos ou ajuste a valor justo"
                frase_rent += f" (Marg.EBIT acima da Marg.Bruta por {_mot_eq})"

            _eb_dist_diag = bool(detalhes.get("ebitda_distorcido") or r.get("ebitda_inconsistente"))
            if (not eh_banco_seg):
                if (not _eb_dist_diag) and div_liq_ebitda is not None:
                    lim_div_ok = 2.5 if eh_utilities else 2.0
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
                    _obs_eb_d = "Dív.Líq/EBITDA contábil desconsiderado por distorção" if _eb_dist_diag else "Dív.Líq/EBITDA indisponível"
                    if div_brut_patrim <= 0.35:
                        frase_rent += f", com baixo endividamento bruto (Dív.Brut/PL de {fmt_num(div_brut_patrim)}x; {_obs_eb_d})"
                    else:
                        frase_rent += f", com endividamento avaliado por Dív.Brut/PL ({fmt_num(div_brut_patrim)}x; {_obs_eb_d})"
            _fcf_lp_d = r.get("fcf_yield")
            if _fcf_lp_d is not None and float(_fcf_lp_d) < -5.0:
                frase_rent += f" — atenção: geração de caixa livre negativa de {fmt_num(float(_fcf_lp_d), 1)}%"
            partes.append(frase_rent + ".")

        _teto_mod_d = r.get("preco_teto_modelo")
        _acima_teto_d = bool(_teto_mod_d is not None and cot > float(_teto_mod_d))
        if avg_ms is not None and avg_ms >= 15.0 and not _acima_teto_d:
            frase_val = f"Negocia com ampla margem de segurança consolidada de {avg_ms:+.1f}% abaixo do valor justo"
        elif avg_ms is not None and avg_ms > 0.0:
            if _acima_teto_d:
                frase_val = f"Negocia na zona neutra próxima ao preço-teto do modelo ({avg_ms:+.1f}% abaixo do justo consolidado)"
            else:
                frase_val = f"Negocia com desconto moderado ({avg_ms:+.1f}%) frente aos métodos de valuation"
        elif tem_desc_patr:
            det_p = [f"P/VP de {fmt_num(pvp)}x"]
            if graham is not None and graham > 0.0 and cot > 0.0 and cot <= float(graham):
                det_p.append(f"abaixo do Graham Ajustado (R$ {fmt_num(graham)})")
            frase_val = f"Apresenta desconto patrimonial relevante ({', '.join(det_p)})"
        elif avg_ms is not None:
            frase_val = f"Cotação negocia {acima_justo_pct:.1f}% acima do preço justo consolidado do modelo"
        elif n_metodos == 0:
            frase_val = "Sem lucro positivo ou histórico suficiente para estimar preço justo"
        else:
            frase_val = "Cobertura parcial de preços-teto pelos dados atuais"

        if n_metodos == 1:
            frase_val += " (nota: cobertura de apenas 1 método independente, aplicando trava de confiança)"
        elif n_metodos == 2:
            frase_val += " (cobertura de 2 métodos independentes)"
        if (avg_ms is not None and avg_ms >= 15.0) and (news_score <= -2.0 or news_resumo.startswith(("🔴", "🟠"))):
            if any(k in news_resumo for k in ("Prejuízo", "Crise", "RJ")) or (top_neg and "preju" in _norm_txt(str(top_neg.get("titulo") or ""))):
                frase_val += " (atenção: notícias recentes sinalizam deterioração operacional/prejuízo que pode não estar refletida nos múltiplos de 12m)"
            else:
                frase_val += " (atenção: notícias recentes apontam revisões negativas de analistas ou fluxo vendedor que podem pressionar a cotação)"
        partes.append(frase_val + ".")

        dy_rec_diag = float(detalhes.get("dy_recorrente") or 0.0)
        _anos_hist_diag = int(r.get("anos_hist") or 0)
        if r.get("alertas"):
            partes.append(f"⚠️ Antes de decidir, confirme: {'; '.join(r['alertas'])}.")
        elif eh_value_trap:
            partes.append(f"DY de {fmt_num(dy_12m, 1)}% em 12 meses, que não compensa o risco apontado pela trava.")
        elif _anos_hist_diag < min_anos_dividendos and dy_12m >= 3.5:
            partes.append(
                f"DY de {fmt_num(dy_12m, 1)}% em 12 meses, porém com histórico curto de dividendos "
                f"({_anos_hist_diag} {'ano' if _anos_hist_diag == 1 else 'anos'} < {min_anos_dividendos} anos, sem confirmação de recorrência)."
            )
        elif dy_rec_diag >= 6.0:
            partes.append(f"Excelente perfil para acúmulo e renda passiva com DY recorrente estimado de {fmt_num(dy_rec_diag, 1)}% (DY 12m total: {fmt_num(dy_12m, 1)}%).")
        elif dy_rec_diag >= 3.5 or dy_12m >= 3.5:
            partes.append(f"Entrega retorno intermediário em proventos recorrentes (DY recorrente de {fmt_num(dy_rec_diag, 1)}%; DY 12m total de {fmt_num(dy_12m, 1)}%), equilibrando renda e crescimento.")
        elif dy_12m > 0.0:
            partes.append(f"Dividend yield ainda modesto ({fmt_num(dy_12m, 1)}%), com tese mais apoiada em valor/lucro do que em renda imediata.")
        else:
            partes.append("Não distribui dividendos no momento (DY de 0%), zerando a parcela de renda na nota.")

        texto_fundamentos = " ".join(partes)
        return f"📝 **Diagnóstico Técnico & Fundamentalista:** {texto_fundamentos}\n\n{bloco_news_linhas}"

    if eh_cp:
        partes = []
        trava_ifr_mm200 = bool(detalhes.get("trava_ifr_mm200", False))
        ret_5d_diag = r.get("ret_5d_pct")
        mm200_diag = r.get("mm200")
        preco_firme_cp = (mm200_diag is None or mm200_diag <= 0 or cot >= float(mm200_diag) * 0.97) and (ret_5d_diag is None or float(ret_5d_diag) > -2.5)
        if ifr_14 is not None:
            if trava_ifr_mm200:
                partes.append(
                    f"IFR em {fmt_num(ifr_14, 1)}, porém com trava de tendência acionada (preço distante abaixo da MM50/MM200), "
                    "evitando sinal falso de compra em queda."
                )
            elif 35.0 <= ifr_14 <= 48.0 and eh_value_trap:
                partes.append(
                    f"IFR em {fmt_num(ifr_14, 1)}: o sinal técnico não anula o risco apontado pela trava anti-armadilha."
                )
            elif 35.0 <= ifr_14 <= 48.0 and preco_firme_cp:
                partes.append(
                    f"Em excelente ponto de entrada técnico: o IFR está em {fmt_num(ifr_14, 1)} "
                    "(região de respiro favorável para retomada)."
                )
            elif 35.0 <= ifr_14 <= 48.0:
                partes.append(
                    f"IFR em {fmt_num(ifr_14, 1)} (região de respiro), porém ainda em recuo recente abaixo das médias (aguardar confirmação de piso)."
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

        if ret_5d_diag is not None and float(ret_5d_diag) <= -7.0:
            partes.append(f"Atenção: queda aguda de {fmt_num(float(ret_5d_diag), 1)}% nos últimos 5 pregões.")

        _atr_cp_d = r.get("atr_pct")
        if _atr_cp_d is not None:
            partes.append(f"Volatilidade (ATR 14d) em {fmt_num(float(_atr_cp_d), 1)}%.")

        if razao_vol is not None and razao_vol >= 1.25:
            _vd_cp = r.get("var_dia_pct")
            if detalhes.get("trava_vol_dist"):
                partes.append(f"Volume elevado ({fmt_num(razao_vol, 2)}x) acompanhado de queda recente, acionando trava de distribuição.")
            elif _vd_cp is not None and float(_vd_cp) > 0.0 and ret_5d_diag is not None and float(ret_5d_diag) > 0.0:
                partes.append(f"O volume de negócios acelerou ({fmt_num(razao_vol, 2)}x a média de 60 dias) em direção positiva.")
            elif dist_mm200 is not None and float(dist_mm200) < -15.0 and ret_5d_diag is not None and float(ret_5d_diag) > 0.0:
                partes.append(f"Volume acelerado ({fmt_num(razao_vol, 2)}x) em repique contra tendência abaixo da MM200.")
            else:
                partes.append(f"Volume elevado ({fmt_num(razao_vol, 2)}x a média de 60 dias) com fluxo misto/indefinido.")

        _mms_cands = [float(x) for x in (r.get("mm20"), r.get("mm50"), r.get("mm200")) if x is not None and float(x) > 0.0]
        if _mms_cands and cot > 0.0 and cot < max(_mms_cands):
            _gatilho_cp = max(_mms_cands)
            partes.append(f"Gatilho técnico de reversão completa acima de R$ {fmt_num(_gatilho_cp)}.")

        texto_fundamentos = " ".join(partes)
        return f"📝 **Diagnóstico Técnico & Fundamentalista:** {texto_fundamentos}\n\n{bloco_news_linhas}"

    # Modo Geral (Combinado: 80% Longo Prazo + 20% Curto Prazo)
    if eh_value_trap and riscos_trap:
        base_lp = (
            "⚠️ A tese exige cautela máxima nos fundamentos: a trava anti-armadilha foi acionada devido a "
            f"{', '.join(riscos_trap)}"
        )
    else:
        _disp_g = float(detalhes.get("dispersao") or 1.0)
        _tem_al_g = bool(r.get("alertas"))
        if score_lp >= 72.0 and not _tem_al_g and _disp_g <= 3.5:
            abertura = "Combina números muito fortes de longo prazo"
        elif score_lp >= 58.0 and not _tem_al_g and _disp_g <= 3.0 and (roe is None or float(roe) >= 10.0):
            abertura = "Apresenta boa consistência fundamentalista"
        elif (roe is not None and float(roe) < 5.0) or score_lp < 45.0:
            abertura = "Mostra fundamentos pressionados nesta leitura"
        else:
            abertura = "Mostra fundamentos moderados com ressalvas nesta leitura"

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
        _teto_g_d = r.get("preco_teto_modelo")
        if avg_ms is not None and avg_ms > 5.0:
            if _teto_g_d is not None and cot > float(_teto_g_d):
                base_lp += f" (zona neutra, {avg_ms:+.1f}% abaixo do justo consolidado)"
            else:
                base_lp += f" e margem de segurança consolidada de {avg_ms:+.1f}%"
        elif tem_desc_patr:
            base_lp += " e negocia com desconto patrimonial"
        elif avg_ms is not None and avg_ms < -5.0:
            base_lp += f", embora negocie {acima_justo_pct:.1f}% acima do valor justo consolidado"
        _fcf_g_d = r.get("fcf_yield")
        if _fcf_g_d is not None and float(_fcf_g_d) < -5.0:
            base_lp += f" (atenção: FCF Yield negativo de {fmt_num(float(_fcf_g_d), 1)}%)"

    sinais_alerta_cp = []
    if r.get("news_indisponivel") or not r.get("tem_news", True):
        news_resumo = "INDISPONÍVEL (notícias não coletadas)"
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
    _ver_diag_g = str(r.get("veredito") or "")
    if abs(score_lp - score_cp) >= 25.0 and min(score_lp, score_cp) < 50.0 and not _ver_diag_g.startswith("🟢 Excelente"):
        sinais_alerta_cp.append(f"forte divergência entre LP ({score_lp}) e CP ({score_cp})")

    sinais_pos_cp = []
    if ifr_14 is not None and 35.0 <= ifr_14 <= 56.0 and not detalhes.get("trava_ifr_mm200"):
        sinais_pos_cp.append(f"IFR em ponto técnico atrativo ({fmt_num(ifr_14, 1)})")
    if news_score >= 2.0:
        sinais_pos_cp.append(f"notícias recentes positivas ({news_score:+.1f} — {news_resumo})")
    if razao_vol is not None and razao_vol >= 1.25 and not detalhes.get("trava_vol_dist") and (r.get("var_dia_pct") is None or float(r["var_dia_pct"]) >= 0.0):
        sinais_pos_cp.append(f"volume em aceleração ({fmt_num(razao_vol, 2)}x)")

    if (not eh_value_trap) and score_lp >= 58.0 and (sinais_alerta_cp or detalhes.get("trava_ifr_mm200") or detalhes.get("trava_momento_cp") or detalhes.get("trava_vol_dist")) and not _ver_diag_g.startswith("🟢 Excelente"):
        if sinais_alerta_cp:
            mot_caut = sinais_alerta_cp
        elif detalhes.get("trava_momento_cp"):
            mot_caut = ["trava de momento no curto prazo (cotação abaixo da MM50/MM200 ou recuo recente de 5d)"]
        elif detalhes.get("trava_vol_dist"):
            mot_caut = ["volume elevado em queda recente (trava de distribuição)"]
        else:
            mot_caut = [f"preço abaixo da MM200 ({dist_mm200:+.1f}%)" if dist_mm200 is not None else "tendência de curto prazo ainda frágil"]
        texto_fundamentos = f"{base_lp}, mas sinaliza cautela no curto prazo devido a {' e '.join(mot_caut)}."
    elif (
        sinais_pos_cp and (not sinais_alerta_cp) and score_cp >= 65.0 and (not detalhes.get("trava_ifr_mm200"))
        and abs(score_lp - score_cp) < 25.0
        and (r.get("mm50") is None or float(r.get("cotacao") or 0.0) >= float(r.get("mm50") or 0.0))
        and (r.get("ret_5d_pct") is None or float(r.get("ret_5d_pct")) > -2.0)
    ):
        texto_fundamentos = f"{base_lp}, somando bom momento no curto prazo com {' e '.join(sinais_pos_cp)}."
    elif sinais_alerta_cp:
        texto_fundamentos = f"{base_lp}, além de registrar {' e '.join(sinais_alerta_cp)}."
    elif ifr_14 is not None:
        texto_fundamentos = f"{base_lp}, mantendo quadro técnico equilibrado (IFR em {fmt_num(ifr_14, 1)}) e sentimento de mercado {news_resumo.lower()}."
    else:
        texto_fundamentos = f"{base_lp}, com cobertura técnica indisponível no momento e sentimento de mercado {news_resumo.lower()}."

    return f"📝 **Diagnóstico Técnico & Fundamentalista:** {texto_fundamentos}\n\n{bloco_news_linhas}"


def gerar_relatorio_auditoria_ia_v2(itens: list[dict], ctx: dict) -> str:
    def _num(x, padrao=0.0):
        try:
            if x is None:
                return padrao
            fx = float(x)
            return fx if math.isfinite(fx) else padrao
        except (TypeError, ValueError):
            return padrao

    def _ok_n(x) -> bool:
        try:
            return x is not None and math.isfinite(float(x))
        except (TypeError, ValueError):
            return False

    def _f(v, casas=2, suf=""):
        if not _ok_n(v):
            return "N/D"
        return fmt_num(float(v), casas) + suf

    def _rs(v):
        if not _ok_n(v) or float(v) <= 0:
            return "N/D"
        return "R$ " + fmt_num(float(v))

    def _quantil(vals, q):
        if not vals:
            return 0.0
        k = (len(vals) - 1) * q
        lo, hi = int(math.floor(k)), int(math.ceil(k))
        return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)

    def _dist(chave):
        vals = sorted(_num(r.get(chave)) for r in itens if _ok_n(r.get(chave)))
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
        if _ok_n(lpa) and _num(lpa) > 0.0 and dpa > _num(lpa) * 1.10 and dy > 3.0:
            out.append(("PAYOUT>110%", "DPA 12m " + _rs(dpa) + " > LPA " + _rs(lpa) + " (payout " + _f(dpa / _num(lpa) * 100.0, 0, "%") + ")"))
        dpa6 = r.get("dpa_med_6a")
        if int(r.get("anos_hist") or 0) >= 3 and _ok_n(dpa6) and _num(dpa6) > 0.0 and dpa > _num(dpa6) * 2.0 and dy > 6.0:
            out.append(("BAZIN_PICO", "DPA 12m " + _rs(dpa) + " > 2x média 5a " + _rs(dpa6)))
        ml = r.get("marg_liq")
        if (not eh_bco) and _ok_n(ml) and _num(ml) > 100.0:
            out.append(("MARGEM>100%", "Margem líquida de " + _f(ml, 1, "%")))
        for al_txt in (r.get("alertas") or []):
            if "lucro acima do resultado operacional" in str(al_txt):
                out.append(("LUCRO_NAO_RECORRENTE", str(al_txt)))
                break
        if (not eh_bco) and r.get("ebit_com_equivalencia"):
            _diff_eb_mb = _num(r.get("marg_ebit")) - _num(r.get("marg_bruta"))
            if not (r.get("trilha") == "CONCESSOES_UTILITIES" and _diff_eb_mb <= 15.0):
                out.append(("EBIT>BRUTA", f"Marg.EBIT ({_f(r.get('marg_ebit'), 1, '%')}) > Marg.Bruta ({_f(r.get('marg_bruta'), 1, '%')})"))
        _fcf_an = r.get("fcf_yield")
        if _ok_n(_fcf_an) and (float(_fcf_an) > 30.0 or float(_fcf_an) < -50.0):
            out.append(("FCF_EXTRAORDINARIO", f"FCF Yield de {_f(_fcf_an, 1, '%')} (winsorizado no score)"))
        dle = r.get("div_liq_ebitda")
        if (not eh_bco) and _ok_n(dle) and _num(dle) > 15.0:
            _dbp_an = r.get("div_brut_patrim")
            _obs_dle = " (EBITDA contábil distorcido; neutralizado no score)" if (_ok_n(_dbp_an) and _num(_dbp_an) <= 1.0) else ""
            out.append(("DIVIDA>15x", "Dív.Líq/EBITDA de " + _f(dle, 1, "x") + _obs_dle))
        disp = _num(det.get("dispersao"), 1.0)
        if disp > 5.0:
            out.append(("DISPERSAO>5x", "métodos de preço justo divergem " + _f(disp, 1, "x")))
        refs_roe = [float(x) for x in (r.get("roe_fund"), r.get("roe_i10"), r.get("roe_yf")) if _ok_n(x)]
        if (
            len(refs_roe) >= 2 and (max(refs_roe) - min(refs_roe)) > 8.0
            and _ok_n(r.get("vpa")) and _num(r.get("vpa")) > 0.0
            and _ok_n(r.get("lpa")) and _num(r.get("lpa")) > 0.0
        ):
            out.append((
                "ROE_FONTES",
                "ROE Fund=" + _f(r.get("roe_fund"), 1, "%") + " / I10=" + _f(r.get("roe_i10"), 1, "%") + " / Yahoo=" + _f(r.get("roe_yf"), 1, "%"),
            ))
        pl_used, pl_f = r.get("pl"), r.get("pl_fund")
        if _ok_n(pl_used) and _ok_n(pl_f) and float(pl_used) > 0.0 and float(pl_f) > 0.0:
            if abs(float(pl_used) - float(pl_f)) / max(float(pl_used), float(pl_f)) > 0.40:
                out.append(("PL_FONTES", "P/L usado=" + _f(pl_used) + " vs Fundamentus=" + _f(pl_f)))
        cots_cmp = [float(x) for x in (r.get("cot_yf"), r.get("cotacao_i10"), r.get("cot_fund")) if _ok_n(x) and float(x) > 0.0]
        if len(cots_cmp) >= 2 and ((max(cots_cmp) / min(cots_cmp)) - 1.0) > 0.05:
            out.append(("COT_FONTES", "YF=" + _rs(r.get("cot_yf")) + " / I10=" + _rs(r.get("cotacao_i10")) + " / Fund=" + _rs(r.get("cot_fund"))))
        dyf = r.get("dy_fund")
        if _ok_n(dyf) and dy > 2.0 and abs(dy - _num(dyf)) / max(dy, 0.01) > 0.40:
            out.append(("DY_FONTES", "DY usado " + _f(dy, 2, "%") + " vs Fundamentus " + _f(dyf, 2, "%")))
        nq = int(r.get("news_qtd_30d") or 0)
        nt_itens = r.get("noticias_itens") or []
        teve_pontuada = any(abs(_num(nt.get("sentimento_pts"))) >= 0.1 for nt in nt_itens)
        if nq >= 5 and abs(_num(r.get("news_score"))) < 0.05 and not teve_pontuada:
            out.append(("NEWS_ZERO", str(nq) + " manchetes em 30d e nenhuma pontuou no léxico"))
        dbp = r.get("div_brut_patrim")
        if _ok_n(dbp) and _num(dbp) < 0.0:
            out.append(("DIV_BRUT_NEG", "Dív.Brut/PL negativa (" + _f(dbp) + "x)"))
        vd = r.get("var_dia_pct")
        if _ok_n(vd) and abs(_num(vd)) >= 9.0:
            out.append(("VAR_DIA>=9%", "variação do dia de " + _f(vd, 2, "%") + " (evento, split ou dado atrasado?)"))
        pp = r.get("pt_proj")
        if _ok_n(pp) and cot > 0.0 and _num(pp) > cot * 3.0:
            out.append(("PTPROJ>3x", "PT Projetivo " + _rs(pp) + " > 3x a cotação"))
        d52 = r.get("dist_max_52s_pct")
        if _ok_n(d52) and _num(d52) <= -60.0:
            out.append(("QUEDA52>=60%", "a " + _f(d52, 1, "%") + " da máxima de 52s (queda por provento/evento?)"))
        if abs(_num(r.get("score_lp")) - _num(r.get("score_cp"))) >= 30.0:
            out.append(("GAP_LP_CP>=30", "LP " + _f(r.get("score_lp"), 1) + " vs CP " + _f(r.get("score_cp"), 1)))
        if r.get("_rankeado") and r.get("fonte_yf") != "completo":
            out.append(("SEM_YAHOO_COMPLETO", "ranqueado sem dados Yahoo completos"))
        if not r.get("setor_oficial"):
            out.append(("SEM_SETOR", "setor oficial ausente (caiu na trilha geral)"))
        return out

    agora_s = datetime.now(ctx.get("brt", BRT)).strftime("%d/%m/%Y %H:%M:%S BRT")
    fmt_dec_fn = ctx.get("fmt_decorrido") or fmt_decorrido
    n = len(itens)
    n_rank = sum(1 for r in itens if r.get("_rankeado"))
    aviso_prelim = (
        "ATENÇÃO: O usuário ainda NÃO executou o botão '🏆 Rankear' (Rankeados=0). Os dados abaixo usam apenas Fundamentus + cache parcial, sem Yahoo/I10/Notícias completos."
        if n_rank == 0
        else f"Dados completos ranqueados ativos para {n_rank} de {n} ativo(s) neste dossiê."
    )

    L: list[str] = [
        "**REGRA OBRIGATÓRIA DE RESPOSTA:** Sempre comece a **PRIMEIRA LINHA** da sua resposta com a nota geral de 0,0 a 10,0 sobre como está a análise (exatamente no formato `Nota Geral: X,X / 10,0`), antes de qualquer título ou explicação.",
        "",
        "# INSTRUÇÃO PARA AUDITORIA RIGOROSA (META: NOTA 10/10) — PAINEL VALUATION B3",
        "Você está recebendo este dossiê em uma **conversa nova (sem contexto prévio)**.",
        "**Seu papel:** atue como auditor quantitativo sênior, analista CNPI fundamentalista/técnico da B3 e engenheiro de dados financeiros, com **rigor máximo e zero complacência** (não dê elogios vazios nem suavize problemas).",
        "**Meu objetivo:** identificar **TODAS as melhorias necessárias** (no modelo matemático, reconciliação de dados, trilhas setoriais, análise técnica, motor de notícias, travas e vereditos) para elevar esta análise e este ranking a uma **nota 10/10 real**. Depois da sua auditoria, vou colar sua resposta no meu editor para implementar tudo.",
        "",
        f"Gerado em: {agora_s}",
        f"Ativos neste relatório: {n} | Universo B3 carregado: {ctx.get('universo_total', 'N/D')} | No filtro atual: {ctx.get('filtrados_total', 'N/D')} | Rankeados: {ctx.get('rankeados_total', 'N/D')}",
        f"Status do ranking: {aviso_prelim}",
        "",
    ]

    if not itens:
        L.extend([
            "Nenhum ativo encontrado no filtro atual para auditar.",
            "Peço que me oriente mesmo assim se houver sugestões gerais de arquitetura/metodologia com base nos filtros ativos.",
        ])
        return "\n".join(L)

    snap = ctx.get("bg_snap")
    if snap:
        elapsed = max(0.0, time.monotonic() - snap["inicio"])
        pct_job = 100.0 * snap["peso_feito"] / snap["total_peso"] if snap["total_peso"] else 0.0
        estado_job = (
            f"{ctx.get('bg_estado', 'idle')} — {fmt_num(pct_job, 1)}% (etapa: {snap['etapa'] or 'nenhuma'} "
            f"{snap['etapa_feitos']}/{snap['etapa_total']}); concluído={snap['done']}; cancelado={snap['cancelled']}; "
            f"decorrido={fmt_dec_fn(elapsed)}"
        )
    else:
        estado_job = f"{ctx.get('bg_estado', 'idle')} (sem job ativo)"

    cov_full = sum(1 for r in itens if r.get("fonte_yf") == "completo")
    cov_leve = sum(1 for r in itens if r.get("fonte_yf") == "leve")
    cov_aus = sum(1 for r in itens if r.get("fonte_yf") == "ausente")
    cov_i10 = sum(1 for r in itens if r.get("tem_i10"))
    news_fail = sum(1 for r in itens if r.get("news_indisponivel"))
    cov_news = sum(1 for r in itens if r.get("tem_news") and not r.get("news_indisponivel"))
    news_nao_coletada = sum(1 for r in itens if not r.get("tem_news"))
    sem_setor = [r["ticker"] for r in itens if not r.get("setor_oficial")]

    campos_cov_chk = [
        ("P/L", "pl"), ("P/VP", "pvp"), ("ROE", "roe"), ("ROIC", "roic"), ("Marg.Líq", "marg_liq"),
        ("Marg.EBIT", "marg_ebit"), ("EV/EBITDA", "ev_ebitda"), ("Dív.Líq/EBITDA", "div_liq_ebitda"),
        ("Dív.Brut/PL", "div_brut_patrim"), ("Cresc.Rec.5a", "cresc_rec_5a"), ("Cresc.Lucro.5a", "cresc_lucro_5a"),
        ("FCF Yield", "fcf_yield"), ("IFR14", "ifr_14"), ("MM200", "mm200"), ("Vol 5d/60d", "razao_volume"),
        ("Justo Consol.", "pt_justo_consolidado"),
    ]
    cov_campos_txt = " | ".join(
        f"{lbl}: {sum(1 for r in itens if _ok_n(r.get(ch)))}/{n}" for lbl, ch in campos_cov_chk
    )

    L.extend([
        "## 1. PIPELINE EXECUTADO PARA GERAR O RANKING (ordem real no código)",
        "1) Lista B3 e indicadores base: Fundamentus (resultado.php, cache 15 min) — cotação, P/L, P/VP, ROE, DY, Liq.2m, EV/EBITDA, ROIC, margens, Liq.Corr., Dív.Bruta/PL, Cresc.Rec.5a.",
        "2) Setores: CVM (cad_cia_aberta + FCA) → Fundamentus por setor (em segundo plano) → detalhe individual (≤40 ativos). Classes da mesma empresa herdam o setor (ex.: BBDC3→BBDC4). O setor define a TRILHA do score.",
        "3) Score preliminar (só Fundamentus) ordena a tabela antes do ranking; ativos não rankeados não entram em Radar/Ranking.",
        "4) Ao clicar em 🏆 Rankear (segundo plano): (a) Yahoo leve para não rankeados; (b) Yahoo completo: info/fast_info, histórico 1a (IFR14 de Wilder, MM20/50/200, volume 5d/60d descontando pregão parcial, retornos 5d/30d, máxima 52s), dividendos (DPA 12m, média aparada 5a, anos consecutivos, meses), Dív.Líq/EBITDA, Dív.Líq/FCO e FCF; (c) Investidor10 (cotação, var. dia, P/L, P/VP, LPA, VPA, ROE, ROIC, DY, margens, EV/EBITDA, liquidez, dívida, CAGRs); (d) Google News RSS (janela 30d; até 3 consultas por ativo, até 30 manchetes, priorizando pontuáveis) → classificador léxico → News Score -10..+10.",
        "5) Fusão por ativo (`montar_item_completo`): cotação = Yahoo > I10 > Fundamentus (sinaliza `split_suspeito` se razão fora de [0,4; 2,5]); LPA/VPA = I10 (descartado se divergir >3x do Fundamentus) > Fundamentus > Yahoo; ROE = `_reconciliar_roe` (I10 > Fund > Yahoo, ou o mais próximo de LPA/VPA se divergirem >8 p.p.; anula ROE positivo se VPA≤0 ou LPA≤0; limita [-150%, +150%]); P/L e P/VP recalculados ao vivo (cotação ÷ LPA/VPA; vazio se ≤0); DY/DPA 12m = I10 (descartado se >1,40× Fundamentus) > Yahoo (tolerância ±40% vs Fundamentus) > Fundamentus (com herança de dividendos entre classes da mesma empresa se `anos_hist=0` e `dy=0`); `dpa_base = min(dpa_12m, dpa_med_6a * 1.25)` travado em `≤ LPA` fora de cíclicas; `lpa_val` atenua lucro se `marg_liq > 80%` fora de bancos.",
        "6) Preço justo: tripé {Bazin dinâmico (`dpa_base ÷ yield_exigido`; exige ≥3 anos de dividendos e ROE>0), Graham ajustado por ROE (`Ke 14%`, fator 0,40..1,65 em compounders não cíclicos; excluído se ROE < 4%), Múltiplo Justo Setorial (Gordon P/VP em bancos; EV/EBITDA alvo em utilities/commodities com fallback P/L; P/L justo por crescimento+ROE em Real Estate/Geral)}; mediana (3 métodos) ou média conservadora (2 métodos) → Preço Justo Consolidado (cíclicas ≤ 1,5× Bazin) → MS, Teto e Sobrepreço.",
        "7) `calcular_score` → LP / CP / Geral, travas e veredito → ordenação.",
        f"- Yield exigido Bazin dinâmico: {_f(ctx.get('yield_bazin'), 2, '%')} | Retorno IBOV 30d: {_f(ctx.get('ibov_30d'), 2, '%')}",
        f"- Estado do processamento em segundo plano: {estado_job}",
        f"- Cobertura nos {n} ativos: Yahoo completo={cov_full} | Yahoo leve={cov_leve} | Yahoo ausente={cov_aus} | Investidor10={cov_i10} | Notícias OK={cov_news} | Notícias com falha={news_fail} | Notícias NÃO coletadas={news_nao_coletada} | Rankeados={n_rank}",
        f"- Cobertura por campo: {cov_campos_txt}",
        f"- Sem setor identificado ({len(sem_setor)}): " + (", ".join(sem_setor[:30]) + (" ..." if len(sem_setor) > 30 else "") if sem_setor else "nenhum"),
        *(
            [
                f"- Não rankeados no filtro ({len(ctx['nao_rankeados_motivos'])}): "
                + ", ".join(ctx["nao_rankeados_motivos"][:50])
                + (f" ... (+{len(ctx['nao_rankeados_motivos']) - 50})" if len(ctx["nao_rankeados_motivos"]) > 50 else "")
            ]
            if ctx.get("nao_rankeados_motivos")
            else []
        ),
        "",
        "## 2. FILTROS ATIVOS E CONTEXTO",
        f"- Modo de Análise: {ctx.get('modo_ativo', 'Geral')}",
        f"- Listas rápidas: {', '.join(ctx.get('listas') or []) or 'Nenhuma (Todas)'}",
        f"- Setores específicos: {', '.join(ctx.get('setores') or []) or 'Todos'}",
        f"- Liquidez mínima (2m): {ctx.get('liq', 'N/D')}",
        f"- Filtro de vereditos: {', '.join(ctx.get('vereditos') or []) or 'Todos'}",
        f"- Busca código/tabela: {ctx.get('busca') or 'Nenhuma'}",
        "",
        "## 3. METODOLOGIA, FÓRMULAS E REGRAS VIGENTES (modelo v5.3)",
        "- Score Geral = 0,80 × LP + 0,20 × CP com **monotonicidade estrita por faixas disjuntas**: `🟢 Excelente [76,0..99,0]`, `🔵 Bom [63,0..75,9]` (inclui `Bom (Acumular/Timing)` `[63,0..65,9]`), `🟠 Indeciso [54,0..62,9]`, `🟡 Regular [42,0..53,9]`, `🟣 Esticado [42,0..52,9]`, `⚪ Fraco [28,0..41,9]`, `🔴 Crítico [0,0..27,9]`. Penalidade de liquidez aplicada apenas para `Liq.2m < R$ 1 MI/dia`.",
        "- LP (0–100): Valuation 45 [MS 0–26 × confiança + Múltiplos 12 × fROE + Div/FCF 7 (provento extraordinário payout>105%/DY>18% limitado a lucro/mediana)] + Rentabilidade 28 (curvas côncavas estendidas + conversão de caixa FCF/Lucro) + Saúde 27 (incorporadoras com FCF<-5% sofrem redutor de caixa).",
        "- Tripé de Valuation ortogonal: em `Compounders`, slot Graham usa `P/L Justo` e `Múltiplo Justo` usa obrigatoriamente `EV/EBITDA Justo` ou `FCF Yield Justo` (nunca P/L). Expulsão de `Bazin` exige cumulativamente `payout ≤ 35%`, `DY < 4%`, `FCF ≥ 3%`, `Cresc.Rec ≥ 10%` e `ROE ≥ 15%`. Holdings puras (`GOAU4`, `ITSA4`, `BRAP4`) herdam múltiplos e EV/EBITDA da controlada; `COMMODITIES_CICLICAS` retentoras de caixa (`DY < 3%` ou `payout < 25%`) ficam isentas da trava `1,5× Bazin`; `Incorporadoras` têm teto `ROE ≤ 22%` e atenuação de lucro contábil CPC 28 sem caixa.",
        "- Reconciliação de Dívida & Travas LP: impõe `EV/EBITDA > Dív.Líq/EBITDA`; `ValueTrap` (teto LP 50) isenta concessões de infraestrutura (`Transporte`/`Energia`/`Saneamento`) até `5,5x` com `Liq.Corr ≥ 1,0`, `ROE ≥ 8%` e `Marg.EBIT ≥ 20%`, e aciona trava preventiva se `ROE < 3%`, `Liq.Corr < 1,0` e `Dív.Líq/EBITDA > 4,0x`. `FatorQueda52s` usa drawdown ajustado por retorno total/proventos (`<= -55%`).",
        "- CP (0–100): Médias 25 (penaliza 20% se `Vol < 0,85x`) + IFR 14d 25 (platô `[46..56]`; teto suave abaixo da MM200) + Volume 17,5 + Força rel. IBOV 30d 17,5 + News CP 15. `trava_ifr_mm200` só ativa com `dist_MM200 < -5%`, `MM20` não ascendente e `dist_MM50 < -3%`. Fator único de queda 5d (`0,85` em `-7%..-12%`; `0,75` abaixo de `-12%`).",
        "- Faixa de preço: Teto = `0,85 × Justo`; Sobrepreço = `1,15 × Justo` (cíclicas alavancadas/FCF≤0: `0,75/1,05`; cíclicas sólidas: `0,85/1,15`).",
        "- Notícias: Google News RSS 30d, filtro anti-spam/reviews/TradingView, conversão de trimestre por extenso (`primeiro..quarto trimestre`), parser ponderado de orações adversativas (`apesar de`, `mas`, `enquanto`), alertas críticos de debêntures caras (`>= 20% a.a.`) e adiamento de balanço, clusterização estrita em janela 7d/14d.",
        "- Validação Empírica: módulo Backtest Walk-Forward (até 8 anos, 2018–2026) integrado na Aba 1 calculando Rank IC (Geral, LP e CP), Spread Q5–Q1 e Alpha Q5 vs IBOV.",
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

    ver_scores: dict[str, list[float]] = {}
    trilha_stats: dict[str, dict] = {}
    top15_set = {r["ticker"] for r in rank_geral[:15]}
    for r in itens:
        v_lbl = " ".join(str(r.get("veredito", "")).split()[:2]) or "N/D"
        ver_scores.setdefault(v_lbl, []).append(_num(r.get("score_geral")))
        tr_lbl = (r.get("detalhes_score") or {}).get("trilha") or r.get("trilha") or "N/D"
        ts = trilha_stats.setdefault(tr_lbl, {"lp": [], "g": [], "cp": [], "top15": 0, "exc_bom": 0, "crit": 0})
        ts["lp"].append(_num(r.get("score_lp")))
        ts["g"].append(_num(r.get("score_geral")))
        ts["cp"].append(_num(r.get("score_cp")))
        if r["ticker"] in top15_set:
            ts["top15"] += 1
        if str(r.get("veredito", "")).startswith(("🟢", "🔵")):
            ts["exc_bom"] += 1
        elif str(r.get("veredito", "")).startswith("🔴"):
            ts["crit"] += 1

    sat_val = sum(1 for r in itens if _det(r, "pts_val_lp") >= 44.5)
    sat_ms = sum(1 for r in itens if _det(r, "pts_ms") >= 25.5)
    sat_mult = sum(1 for r in itens if _det(r, "pts_mult") >= 11.8)
    sat_div = sum(1 for r in itens if _det(r, "pts_div") >= 6.8)
    sat_saude = sum(1 for r in itens if _det(r, "pts_saude_lp") >= 26.5)
    sat_rent = sum(1 for r in itens if _det(r, "pts_rent_lp") >= 27.5)
    sat_ifr = sum(1 for r in itens if _det(r, "pts_ifr_cp") >= 24.5)
    lp90 = sum(1 for r in itens if _num(r.get("score_lp")) >= 90.0)
    g85 = sum(1 for r in itens if _num(r.get("score_geral")) >= 85.0)

    n_m0 = sum(1 for r in itens if int(_det(r, "n_metodos")) == 0)
    n_m1 = sum(1 for r in itens if int(_det(r, "n_metodos")) == 1)
    n_m2 = sum(1 for r in itens if int(_det(r, "n_metodos")) == 2)
    n_m3 = sum(1 for r in itens if int(_det(r, "n_metodos")) == 3)
    n_trap = sum(1 for r in itens if r.get("eh_value_trap"))
    n_trava_m200 = sum(1 for r in itens if (r.get("detalhes_score") or {}).get("trava_ifr_mm200"))
    n_trava_vol = sum(1 for r in itens if (r.get("detalhes_score") or {}).get("trava_vol_dist"))
    teto_ativo = sum(1 for r in itens if (r.get("detalhes_score") or {}).get("teto_lp_instavel"))
    n_alerta = sum(1 for r in itens if int(_det(r, "n_alertas")) > 0)
    n_split = sum(1 for r in itens if r.get("split_suspeito"))
    n_fqueda = sum(1 for r in itens if _det(r, "fator_queda", 1.0) < 0.999)

    cats_news: dict[str, int] = {}
    for r in itens:
        for nt in (r.get("noticias_itens") or []):
            c_n = str(nt.get("sentimento_cat", "?"))
            cats_news[c_n] = cats_news.get(c_n, 0) + 1
    tot_nt = sum(cats_news.values())

    ver_resumo_txt = " | ".join(
        f"{k}: {len(v)} (Geral {fmt_num(min(v), 1)}..{fmt_num(max(v), 1)})"
        for k, v in sorted(ver_scores.items(), key=lambda kv: -len(kv[1]))
    )
    trilhas_resumo = []
    for k_t, ts in sorted(trilha_stats.items()):
        nt_t = len(ts["lp"])
        lp_s = sorted(ts["lp"])
        g_s = sorted(ts["g"])
        trilhas_resumo.append(
            f"{k_t}: n={nt_t}, Top15={ts['top15']}, Exc/Bom={ts['exc_bom']}, Crít={ts['crit']}, "
            f"LP(méd={fmt_num(sum(lp_s) / nt_t, 1)}/med={fmt_num(_quantil(lp_s, 0.5), 1)}), "
            f"Geral(méd={fmt_num(sum(g_s) / nt_t, 1)}/med={fmt_num(_quantil(g_s, 0.5), 1)}), "
            f"CP(méd={fmt_num(sum(ts['cp']) / nt_t, 1)})"
        )

    L.extend([
        "## 4. ESTATÍSTICAS AGREGADAS, DISCRIMINAÇÃO E VIÉS",
        "- Score Geral: " + _dist("score_geral"),
        "- Score LP: " + _dist("score_lp"),
        "- Score CP: " + _dist("score_cp"),
        "- Margem de Segurança (%): " + _dist("avg_ms"),
        f"- Saturação (poder de discriminação): Val 45/45={sat_val} [MS 26={sat_ms}, Mult 12={sat_mult}, Div 7={sat_div}] | Rent 28/28={sat_rent} | Saúde 27/27={sat_saude} | IFR 25/25={sat_ifr} | LP≥90={lp90} | Geral≥85={g85}",
        f"- Métodos no tripé: 3 métodos={n_m3} | 2 métodos={n_m2} | 1 método={n_m1} | 0 método={n_m0}",
        f"- Travas acionadas: ValueTrap={n_trap} | Trava IFR×MM200={n_trava_m200} | Trava Volume={n_trava_vol} | Teto Instabilidade LP={teto_ativo} | Alertas Graves={n_alerta} | Queda 52s={n_fqueda} | Split Suspeito={n_split}",
        "- Vereditos (qtd e faixa de Score Geral): " + ver_resumo_txt,
        "- Desempenho por Trilha (checar viés setorial):",
        *[f"    · {ln_t}" for ln_t in trilhas_resumo],
        "- Manchetes lidas por categoria do classificador: "
        + (" | ".join(f"{k}: {v} ({fmt_num(100.0 * v / tot_nt, 0)}%)" for k, v in sorted(cats_news.items(), key=lambda kv: -kv[1])) if tot_nt else "nenhuma"),
        "",
    ])

    # --- 5. Anomalias ---
    cont_cat: dict[str, int] = {}
    for lst in anom.values():
        for cat, _ in lst:
            cont_cat[cat] = cont_cat.get(cat, 0) + 1
    L.append("## 5. ANOMALIAS DETECTADAS AUTOMATICAMENTE (candidatas a erro de dado, divergência entre fontes ou falha de regra)")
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
        det_r = r.get("detalhes_score") or {}
        L.append(
            f"{i}º {r['ticker']} ({r.get('nome', '')}) [{det_r.get('trilha', '?')}] | "
            f"Geral {r['score_geral']} (LP {r['score_lp']} | CP {r['score_cp']} | News {_num(r.get('news_score')):+.1f}) | "
            f"MS {_f(det_r.get('ms_bruta'), 0, '%')} | {r.get('veredito', '')}"
        )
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
        cand += sorted(itens, key=lambda x: len(anom[x["ticker"]]), reverse=True)[:5]
        sel, vistos = [], set()
        for r_s in cand:
            if r_s["ticker"] not in vistos:
                vistos.add(r_s["ticker"])
                sel.append(r_s)
        nota_sel = "top 12 Geral + top 4 LP + top 4 CP + 3 piores + 5 mais anômalos"
    L.append(f"## 7. ANÁLISE DETALHADA ({len(sel)} ativos: {nota_sel})")

    for r in sel:
        tk = r["ticker"]
        det = r.get("detalhes_score") or {}
        mp = det.get("metodos_precos") or {}
        dfp = _dados_faixa_preco(r)
        top_p = r.get("top_noticia_pos")
        top_n = r.get("top_noticia_neg")
        j_g = re.sub(r"<[^>]+>", "", gerar_justificativa_detalhada(r, "score_geral", ctx=ctx).split("\n\n")[0])
        j_lp = re.sub(r"<[^>]+>", "", gerar_justificativa_detalhada(r, "score_lp", ctx=ctx).split("\n\n")[0])
        j_cp = re.sub(r"<[^>]+>", "", gerar_justificativa_detalhada(r, "score_cp", ctx=ctx).split("\n\n")[0])
        graham_obs = f" (EXCLUÍDO do tripé: {det.get('motivo_graham_excl') or 'perfil/dados'})" if det.get("graham_fora_tripe") else (f" (EXCLUÍDO: {det.get('motivo_graham_excl')})" if det.get("motivo_graham_excl") else "")
        if det.get("prejuizo_sem_valuation"):
            graham_obs += " | SEM VALUATION: prejuízo/ROE ≤ 0"
        L.extend([
            f"### {tk} — {r.get('nome', tk)} | Setor: {r.get('setor_oficial') or 'N/D'} | Trilha: {det.get('trilha', '?')} (Transmissora={r.get('eh_transmissora', False)}) | Posições: Geral {pos_g[tk]}º · LP {pos_lp[tk]}º · CP {pos_cp[tk]}º",
            f"- Cotação: R$ {fmt_num(_num(r.get('cotacao')))} | Var. dia: {_f(r.get('var_dia_pct'), 2, '%')} | Liquidez 2m: R$ {fmt_bi_mi(r.get('liq_2m'))} | SplitSuspeito={r.get('split_suspeito', False)}",
            f"- Scores: Geral={r['score_geral']} | LP={r['score_lp']} [Val={det.get('pts_val_lp', 0)}/45 (MS={det.get('pts_ms', 0)}/26 [conf {det.get('fator_confianca', 1)}], Múlt={det.get('pts_mult', 0)}×{det.get('fator_roe_val', 1)}={round(_num(det.get('pts_mult')) * _num(det.get('fator_roe_val'), 1), 1)}/12, Div={det.get('pts_div', 0)}/7), Rent={det.get('pts_rent_lp', 0)}/28, Saúde={det.get('pts_saude_lp', 0)}/27 | bruto={det.get('lp_bruto', 0)} → pós-teto/trap={det.get('lp_pos_teto', 0)} (teto LP={det.get('teto_lp_instavel') or 'não'}, ValueTrap={r.get('eh_value_trap', False)})] | CP={r['score_cp']}{' (INDISPONÍVEL/sem IFR)' if det.get('cp_indisponivel') else ''} [Médias+Estr={det.get('pts_medias_cp', 0)}/30, IFR={det.get('pts_ifr_cp', 0)}/25 (teto {det.get('teto_ifr_aplicado', 25)}), Vol={det.get('pts_vol_cp', 0)}/15, IBOV={det.get('pts_ibov_cp', 0)}/15, News={det.get('pts_news_cp', 0)}/15, FatorQueda5d={det.get('fator_queda_5d_cp', 1)}, trava IFR×MM200={det.get('trava_ifr_mm200')}, trava volume={det.get('trava_vol_dist')}] | Cobertura×Liquidez={det.get('fator_cobertura', 1)}×{det.get('fator_liquidez', 1)} | FatorQueda52s={det.get('fator_queda', 1)} | FatorAlerta={det.get('fator_alerta', 1)}",
            f"- Veredito: {r.get('veredito', '')} | Motivos: {'; '.join(r.get('motivos') or []) or 'Nenhum'}",
            f"- Preço justo: Bazin={_rs(mp.get('bazin'))} | Graham Adj (bruto)={_rs(r.get('graham'))}{graham_obs} | {det.get('rotulo_slot_graham', 'Graham Adj')} (no tripé)={_rs(mp.get('graham'))} | Múlt. Justo (no tripé)={_rs(mp.get('mult_justo'))} | métodos usados={det.get('n_metodos', 0)} | dispersão={det.get('dispersao', 'N/D')}x | Justo Consolidado={_rs(r.get('pt_justo_consolidado'))} | MS bruta={_f(det.get('ms_bruta'), 1, '%')} (MS pontuada={_f(r.get('avg_ms'), 1, '%')})",
            f"- Faixa de preço ({dfp['regra_sp_lbl']}): Desconto={dfp['z_desc']} | Neutra={dfp['z_neutro']} | Sobrepreço={dfp['z_sobre']} | {re.sub(r'[*]+', '', dfp['veredito_px'])}",
            f"- Fundamentalistas: P/L={_f(r.get('pl'))} (Fund={_f(r.get('pl_fund'))}) | P/VP={_f(r.get('pvp'))} | ROE={_f(r.get('roe'), 1, '%')} | ROIC={_f(r.get('roic'), 1, '%')} | Marg.Líq={_f(r.get('marg_liq'), 1, '%')} | Marg.EBIT={_f(r.get('marg_ebit'), 1, '%')} | Marg.Bruta={_f(r.get('marg_bruta'), 1, '%')} | EV/EBITDA={_f(r.get('ev_ebitda'))} | Liq.Corr={_f(r.get('liq_corr'))} | Dív.Líq/EBITDA={_f(r.get('div_liq_ebitda'))} | Dív.Líq/FCO={_f(r.get('div_liq_fco'))} | Dív.Brut/PL={_f(r.get('div_brut_patrim'))} | Cresc.Rec.5a={_f(r.get('cresc_rec_5a'), 1, '%')} | Cresc.Lucro.5a={_f(r.get('cresc_lucro_5a'), 1, '%')} | FCF Yield={_f(r.get('fcf_yield'), 1, '%')} | LPA={_rs(r.get('lpa'))} | VPA={_rs(r.get('vpa'))}",
            f"- Dividendos: DY 12m={_f(r.get('dy_12m'), 2, '%')} (recorrente usado no score={_f(det.get('dy_recorrente'), 2, '%')}) | DPA 12m={_rs(r.get('dpa_12m'))} | payout 12m={_f(None if det.get('payout_12m') is None else det.get('payout_12m') * 100.0, 0, '%')} | DPA média aparada 5a={_rs(r.get('dpa_med_6a'))} ({r.get('anos_hist', 0)}a, {r.get('anos_divs_consec', 0)} consec.) | DPA Proj={_rs(r.get('dpa_proj'))} | PT Méd 5a={_rs(r.get('pt_med'))} | PT Proj={_rs(r.get('pt_proj'))} | PT Bazin={_rs(r.get('pt_bazin'))}",
            f"- Técnicos: IFR(14)={_f(r.get('ifr_14'), 1)} | MM20={_rs(r.get('mm20'))} (incl+={r.get('mm20_incl_pos')}) | MM50={_rs(r.get('mm50'))} (dist {_f(r.get('dist_mm50_pct'), 1, '%')}) | MM200={_rs(r.get('mm200'))} (dist {_f(r.get('dist_mm200_pct'), 1, '%')}) | Máx 52s dist={_f(r.get('dist_max_52s_pct'), 1, '%')} | Mín 52s dist={_f(r.get('dist_min_52s_pct'), 1, '%')} | ATR 14d={_f(r.get('atr_pct'), 1, '%')} | Ret 5d={_f(r.get('ret_5d_pct'), 1, '%')} | Vol 5d/60d={_f(r.get('razao_volume'), 2, 'x')} | Força rel. IBOV 30d={_f(r.get('forca_rel_ibov_30d'), 1, ' p.p.')}",
            f"- Fontes e consistência: cotação Yahoo={_rs(r.get('cot_yf'))} | I10={_rs(r.get('cotacao_i10'))} | Fundamentus={_rs(r.get('cot_fund'))} → usada={_rs(r.get('cotacao'))} | ROE Fund={_f(r.get('roe_fund'), 1, '%')} / I10={_f(r.get('roe_i10'), 1, '%')} / Yahoo={_f(r.get('roe_yf'), 1, '%')} → usado={_f(r.get('roe'), 1, '%')} | DY Fund={_f(r.get('dy_fund'), 2, '%')} / I10={_f(r.get('dy_i10'), 2, '%')} / YF={_rs(r.get('dpa_12m_yf'))} → usado={_f(r.get('dy_12m'), 2, '%')} | Yahoo={r.get('fonte_yf')} | I10={'sim' if r.get('tem_i10') else 'não'}",
            f"- Notícias 30d: Score={_num(r.get('news_score')):+.1f} | Resumo={r.get('news_resumo', '') if r.get('tem_news') else 'INDISPONÍVEL (não coletadas)'} | Qtd 7d={r.get('news_qtd_7d', 0)} / 30d={r.get('news_qtd_30d', 0)} | RJ={r.get('news_tem_rj', False)}"
            + (f" | Top+: '{top_p.get('titulo', '')}'" if top_p else "")
            + (f" | Top-: '{top_n.get('titulo', '')}'" if top_n else ""),
        ])
        _nts_all = r.get("noticias_itens") or []
        _nts_pos = sorted([n_ for n_ in _nts_all if _num(n_.get("sentimento_pts")) > 0], key=lambda n_: (_num(n_.get("sentimento_pts")), float(n_.get("ts") or 0.0)), reverse=True)[:5]
        _nts_neg = sorted([n_ for n_ in _nts_all if _num(n_.get("sentimento_pts")) < 0], key=lambda n_: (_num(n_.get("sentimento_pts")), -float(n_.get("ts") or 0.0)))[:5]
        _nts_seen = {id(n_) for n_ in (_nts_pos + _nts_neg)}
        _nts_rest = [n_ for n_ in _nts_all if id(n_) not in _nts_seen][:max(0, 10 - len(_nts_pos) - len(_nts_neg))]
        for nt in (_nts_pos + _nts_neg + _nts_rest):
            L.append(
                f"    · [{nt.get('tag', '')}] {_num(nt.get('sentimento_pts')):+.1f} | {nt.get('data_str', '')} | "
                f"{str(nt.get('titulo', ''))[:135]} ({nt.get('fonte', '')})"
            )
        L.append("- Anomalias: " + ("; ".join(f"[{c}] {m}" for c, m in anom[tk]) if anom[tk] else "nenhuma"))
        L.extend([
            f"- Diagnóstico Geral: {j_g}",
            f"- Diagnóstico LP: {j_lp}",
            f"- Diagnóstico CP: {j_cp}",
            "",
        ])

    # --- 8. Demais ativos (linha única) + Amostra de notícias neutras ---
    vistos_det = {r["ticker"] for r in sel}
    restantes = [r for r in rank_geral if r["ticker"] not in vistos_det]
    if restantes:
        L.append(f"## 8. DEMAIS ATIVOS (uma linha por ativo, {min(len(restantes), 250)} de {len(restantes)})")
        for r in restantes[:250]:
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

    neutras_amostra: list[str] = []
    vistos_nw_a: set[str] = set()
    for r in rank_geral:
        for nt in (r.get("noticias_itens") or []):
            if nt.get("sentimento_cat") in ("neutro", "corporativo") and abs(_num(nt.get("sentimento_pts"))) < 0.05:
                tit_nt = str(nt.get("titulo") or "").strip()
                if not tit_nt or tit_nt in vistos_nw_a:
                    continue
                if re.search(r"%|r\$|\bbi\b|\bmi\b|\b(?:lucr|preju|divid|jcp|ebitda|receit|divida|rating|alvo|recompra|fusao|aquis|venda|compra|contrato|multa|investiga)\w*", _norm_txt(tit_nt)):
                    vistos_nw_a.add(tit_nt)
                    neutras_amostra.append(f"- {r['ticker']} [{nt.get('tag', '')}]: {tit_nt[:135]} ({nt.get('fonte', '')})")
                    if len(neutras_amostra) >= 25:
                        break
        if len(neutras_amostra) >= 25:
            break
    if neutras_amostra:
        L.append("## 8.1 AMOSTRA DE MANCHETES NEUTRAS/CORPORATIVAS COM TERMOS FINANCEIROS (caça a falsos negativos do léxico)")
        L.extend(neutras_amostra)
        L.append("")

    L.extend([
        "## 9. ROTEIRO OBRIGATÓRIO DA SUA AUDITORIA (COMO CHEGAR À NOTA 10/10)",
        "Entregue uma auditoria técnica implacável e estruturada exatamente nos blocos abaixo, para que eu possa enviar sua resposta direto para implementação no código:",
        "",
        "### Bloco 1 — Placar Rigoroso Atual (0,0 a 10,0)",
        "**Lembrete obrigatório:** a **Nota Geral de 0,0 a 10,0** já deve aparecer na **PRIMEIRA LINHA da sua resposta** (`Nota Geral: X,X / 10,0`). Abaixo, dê também a nota de 0,0 a 10,0 para cada eixo (só dê 10/10 se realmente não houver defeitos):",
        "1. Qualidade, Cobertura e Reconciliação dos Dados (Fundamentus × Investidor10 × Yahoo × CVM)",
        "2. Valuation, Preços-Teto e Modelagem Fundamentalista (LP e 5 Trilhas Setoriais)",
        "3. Análise Técnica e Timing de Curto Prazo (CP)",
        "4. Motor de Notícias e Análise de Sentimento",
        "5. Calibração de Pesos, Travas, Vereditos e Poder de Discriminação do Ranking",
        "6. Clareza, Fidelidade e Utilidade Prática do Diagnóstico Textual",
        "Para cada eixo abaixo de 10/10, diga **objetivamente o que impediu o 10/10**.",
        "",
        "### Bloco 2 — Lista Completa e Priorizada de Todas as Melhorias para Nota 10/10",
        "Liste **todas** as melhorias necessárias (classificadas em `[CRÍTICA]`, `[ALTA]`, `[MÉDIA]`, `[REFINAMENTO]`).",
        "Para CADA melhoria, informe obrigatoriamente:",
        "- **Problema exato e evidência nos dados acima** (cite tickers, anomalias, sub-scores ou estatísticas da seção 4/5/7);",
        "- **Por que isso distorce a análise / tira nota**;",
        "- **Especificação exata da correção** (nova fórmula, threshold, regra setorial, validação cruzada entre fontes ou tratamento de exceção) pronta para virar código em Python.",
        "",
        "### Bloco 3 — Auditoria Nominal do Ranking (Posições Suspeitas)",
        "- Aponte quais ativos parecem **superavaliados** (alto no ranking sem merecer) ou **subavaliados/penalizados injustamente** e explique a causa matemática exata.",
        "",
        "### Bloco 4 — Auditoria do Motor de Notícias (Falsos Positivos e Falsos Negativos)",
        "- Analise as manchetes da seção 7 e da seção 8.1;",
        "- Liste manchetes mal classificadas e proponha **novas frases, padrões regex, regras de contexto/negação ou ajustes de peso** para o léxico.",
        "",
        "### Bloco 5 — Checklist Final Rumo ao 10/10",
        "- Resuma em ordem de prioridade o pacote mínimo de mudanças que, uma vez aplicadas, fariam você dar **nota 10/10** na próxima rodada de auditoria.",
    ])
    return "\n".join(L)
