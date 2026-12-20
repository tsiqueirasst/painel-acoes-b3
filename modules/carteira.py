"""Lógica de consolidação de carteira, preço médio, impostos, proventos e rebalanceamento."""

from datetime import date, timedelta
import math
import re

import pandas as pd

from modules.ranking_filtros import _norm_txt, fmt_num

_RF_TIPOS_RE = re.compile(r"\b(?:renda fixa|cdb|lci|lca|tesouro|rdb|cri|cra|debent\w*)\b")


def _eh_renda_fixa(tipo_ativo: str) -> bool:
    return bool(_RF_TIPOS_RE.search(_norm_txt(str(tipo_ativo or ""))))


def consolidar_carteira_por_ativo(lancamentos: list[dict]) -> dict[str, dict]:
    """Posição por ativo. O PM segue o critério do Investidor 10: média ponderada de qtd × preço,
    SEM somar corretagem/emolumentos/taxas (essas ficam só em `taxas`, informativo)."""
    ordenados = sorted(lancamentos, key=lambda x: x["data"])
    posicoes: dict[str, dict] = {}
    for l in ordenados:
        t = l["ticker"]
        if t not in posicoes:
            posicoes[t] = {
                "qtd": 0.0,
                "custo": 0.0,
                "pm": 0.0,
                "taxas": 0.0,
                "primeira_data": l["data"],
                "tipo_ativo": l.get("tipo_ativo", "Ações"),
            }
        p = posicoes[t]
        custos = float(l.get("custos", 0.0) or 0.0)
        if l.get("tipo", "C") == "C":
            p["qtd"] += l["qtd"]
            p["custo"] += l["qtd"] * l["preco"]
            p["taxas"] += custos
            p["pm"] = (p["custo"] / p["qtd"]) if p["qtd"] > 0 else 0.0
        else:
            qtd_v = min(p["qtd"], l["qtd"])
            p["qtd"] -= qtd_v
            p["custo"] = p["qtd"] * p["pm"]
    return {t: v for t, v in posicoes.items() if v["qtd"] > 0}


TAXA_B3_COMPRA = 0.0003238  # taxas da B3 sobre compras de ações, calibrada pelos valores da corretora


def somar_taxa_b3_no_investido(posicoes: dict, lancamentos: list[dict]) -> dict:
    """Soma as taxas da B3 ao valor investido das ações. Quantidade e preço médio não mudam.
    A taxa é calculada por ativo e dia de compra, arredondada para cima no centavo."""
    compras: dict[tuple, float] = {}
    for l in lancamentos:
        if l.get("tipo", "C") == "C":
            chave = (l["ticker"], str(l.get("data"))[:10])
            compras[chave] = compras.get(chave, 0.0) + float(l["qtd"]) * float(l["preco"])
    novas = {}
    for t, p in posicoes.items():
        if str(p.get("tipo_ativo") or "Ações") != "Ações" or t.endswith("-BRL"):
            novas[t] = p
            continue
        valores = [v for (tk, _), v in compras.items() if tk == t]
        total = sum(valores)
        taxa = sum(math.ceil(v * TAXA_B3_COMPRA * 100 - 1e-7) / 100 for v in valores)
        fator = 1 + taxa / total if total > 0 else 1.0  # após venda, mantém a taxa proporcional ao que restou
        novas[t] = {**p, "custo": p["custo"] * fator}
    return novas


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
        elif tp_ev == "rend_trib":
            liquidos.append((dt_ref, vb * 0.775))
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


def detalhar_proventos_a_receber(
    lancs: list[dict], pagamentos: list, hoje: pd.Timestamp, ticker: str = ""
) -> list[dict]:
    """Lista proventos com Data-Com atingida e pagamento futuro (ou sem data definida), com valores bruto, IRRF e líquido."""
    if not pagamentos:
        return []
    hoje = hoje.normalize()
    limite_ant = hoje - timedelta(days=365)
    itens_raw: list[tuple[pd.Timestamp, date, date | None, float, float, float, str]] = []
    divs_mes: dict[tuple[int, int], float] = {}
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
            val_b = float(qtd) * float(valor)
            dt_ref = pd.Timestamp(dt_pag) if dt_pag is not None else max(dt_com_ts, hoje)
            if tp_ev == "div" and dt_ref.year >= 2026:
                ch_m = (dt_ref.year, dt_ref.month)
                divs_mes[ch_m] = divs_mes.get(ch_m, 0.0) + val_b
            itens_raw.append((dt_ref, dt_com_ts.date(), pd.Timestamp(dt_pag).date() if dt_pag is not None else None, float(qtd), float(valor), val_b, tp_ev))

    detalhes: list[dict] = []
    for dt_ref, dt_com_d, dt_pag_d, qtd_f, val_ac, val_b, tp_ev in itens_raw:
        if tp_ev == "jcp":
            aliq_jcp = 0.175 if dt_ref.year >= 2026 else 0.15
            ir_v = val_b * aliq_jcp
            tipo_lbl = "JCP"
        elif tp_ev == "div" and dt_ref.year >= 2026 and divs_mes.get((dt_ref.year, dt_ref.month), 0.0) > 50_000.0:
            ir_v = val_b * 0.10
            tipo_lbl = "Dividendo"
        else:
            ir_v = 0.0
            tipo_lbl = "Rend." if tp_ev == "rend" else "Dividendo"
        detalhes.append({
            "ticker": ticker,
            "tipo": tipo_lbl,
            "tp_ev": tp_ev,
            "data_com": dt_com_d,
            "data_pag": dt_pag_d,
            "qtd": qtd_f,
            "valor_acao": val_ac,
            "valor_bruto": val_b,
            "ir": ir_v,
            "valor_liquido": max(0.0, val_b - ir_v),
        })
    return detalhes


def calcular_proventos_a_receber(
    lancs: list[dict], pagamentos: list, hoje: pd.Timestamp, descontar_ir: bool = True
) -> float:
    """Soma proventos (líquidos de IRRF se descontar_ir=True) com Data-Com atingida e pagamento futuro (ou sem data definida)."""
    itens = detalhar_proventos_a_receber(lancs, pagamentos, hoje)
    chave = "valor_liquido" if descontar_ir else "valor_bruto"
    return sum(float(it[chave]) for it in itens)


def calcular_posicao_em(lancs_rv: list[dict], dt_ref: pd.Timestamp) -> dict[str, dict]:
    dt_lim = dt_ref.normalize()
    ate = [l for l in lancs_rv if pd.to_datetime(l["data"]).normalize() <= dt_lim]
    return somar_taxa_b3_no_investido(consolidar_carteira_por_ativo(ate), ate)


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
            if compra:
                qtd_disp[t] = qtd_disp.get(t, 0.0) + l["qtd"]
                fluxo += l["qtd"] * l["preco"]
            else:
                qtd_v = min(qtd_disp.get(t, 0.0), l["qtd"])
                qtd_disp[t] = qtd_disp.get(t, 0.0) - qtd_v
                if qtd_v > 0:
                    fluxo -= qtd_v * l["preco"]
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


def calcular_rebalanceamento_aporte(
    pool_bruto: list[dict],
    elegiveis_ap: list[dict],
    valor_aporte: float,
    total_atual_rv: float,
    chave_sc_ap: str,
    modo_manual_ap: bool,
    qtd_rec_ap: int,
) -> dict:
    """Ranqueia candidatos e distribui o valor do aporte em lotes inteiros."""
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

        if modo_manual_ap:
            prioridade = (0.58 * sc_ap) + (0.32 * pts_desc) + (0.10 * pts_rebal)
        else:
            prioridade = (0.50 * sc_ap) + (0.30 * pts_desc) + (0.20 * pts_rebal)

        ver_ap = str(c_ap.get("veredito") or "")
        if c_ap.get("eh_value_trap") or ver_ap.startswith("🔴 Crítico"):
            fator_risco_ap = 0.35
        elif ver_ap.startswith("🟣 Esticado"):
            fator_risco_ap = 0.55
        elif ver_ap.startswith("🟡 Regular (Acima"):
            fator_risco_ap = 0.68
        elif ver_ap.startswith("🟠 Indeciso"):
            fator_risco_ap = 0.78
        elif ver_ap.startswith("🟡 Regular"):
            fator_risco_ap = 0.90
        elif ver_ap.startswith("🔵 Bom"):
            fator_risco_ap = 1.05
        elif ver_ap.startswith("🟢 Excelente"):
            fator_risco_ap = 1.15
        else:
            fator_risco_ap = 1.00

        ifr_ap = c_ap.get("ifr_14")
        trava_ifr_ap = bool((c_ap.get("detalhes_score") or {}).get("trava_ifr_mm200"))
        if ifr_ap is not None and 30.0 <= float(ifr_ap) <= 48.0 and not trava_ifr_ap:
            fator_ifr_ap = 1.06
        elif ifr_ap is not None and float(ifr_ap) >= 70.0:
            fator_ifr_ap = 0.85
        else:
            fator_ifr_ap = 1.00

        forca_analise = max(8.0, prioridade * fator_risco_ap * fator_ifr_ap)
        cands_ranqueados.append({
            **c_ap,
            "_prioridade": prioridade,
            "_forca_analise": forca_analise,
            "_sc_ativo": sc_ap,
            "_desc_teto_pct": desc_teto_pct,
            "_peso_atual": peso_atual_ap,
            "_eh_novo_fav": (saldo_ap == 0.0),
        })

    cands_ranqueados.sort(key=lambda x: x["_forca_analise"], reverse=True)
    compraveis = [c for c in cands_ranqueados if float(c["cotacao"]) <= valor_aporte]
    nao_compraveis_m = [c["ticker"] for c in cands_ranqueados if float(c["cotacao"]) > valor_aporte] if modo_manual_ap else []

    if not compraveis:
        return {
            "cands_ranqueados": cands_ranqueados,
            "compraveis": [],
            "nao_compraveis_m": nao_compraveis_m,
            "menor_px": min(float(c["cotacao"]) for c in cands_ranqueados),
            "sugestoes_finais": [],
            "total_alocado": 0.0,
            "saldo_restante": float(valor_aporte),
            "sem_lote_m": [],
        }

    top_ap = compraveis if modo_manual_ap else compraveis[:int(qtd_rec_ap)]
    poderes_ap = [((float(c["_forca_analise"]) / 50.0) ** 2.0) for c in top_ap]
    soma_poderes_ap = sum(poderes_ap)
    pesos_dist = (
        [p / soma_poderes_ap for p in poderes_ap]
        if soma_poderes_ap > 0.0
        else [1.0 / len(top_ap)] * len(top_ap)
    )

    qtds_ap = [0] * len(top_ap)
    saldo_restante = float(valor_aporte)

    # Pass 1: distribuição proporcional inicial baseada nas porcentagens da análise
    for idx_a, (cand_a, w_a) in enumerate(zip(top_ap, pesos_dist)):
        fatia = valor_aporte * w_a
        px_a = float(cand_a["cotacao"])
        q_a = int(min(fatia, saldo_restante) // px_a)
        if q_a > 0:
            qtds_ap[idx_a] += q_a
            saldo_restante -= q_a * px_a

    # Pass 2: aproveitamento do troco priorizando quem ficou mais abaixo da % alvo definida pela análise
    while True:
        cands_troco = [
            (
                idx_a,
                ((valor_aporte * pesos_dist[idx_a]) - (qtds_ap[idx_a] * float(cand_a["cotacao"]))) / max(1.0, valor_aporte * pesos_dist[idx_a]),
                float(cand_a["_forca_analise"]),
            )
            for idx_a, cand_a in enumerate(top_ap)
            if float(cand_a["cotacao"]) <= saldo_restante + 1e-9
        ]
        if not cands_troco:
            break
        best_idx_t = max(cands_troco, key=lambda x: (x[1], x[2]))[0]
        px_b = float(top_ap[best_idx_t]["cotacao"])
        qtds_ap[best_idx_t] += 1
        saldo_restante -= px_b

    sugestoes_finais = []
    total_alocado = 0.0
    sem_lote_m = []
    for idx_a, cand_a in enumerate(top_ap):
        q_f = qtds_ap[idx_a]
        if q_f <= 0:
            if modo_manual_ap:
                sem_lote_m.append(f"{cand_a['ticker']} ({fmt_num(pesos_dist[idx_a] * 100.0, 1)}%)")
            continue
        px_a = float(cand_a["cotacao"])
        total_alocado += q_f * px_a

    for idx_a, cand_a in enumerate(top_ap):
        q_f = qtds_ap[idx_a]
        if q_f <= 0:
            continue
        px_a = float(cand_a["cotacao"])
        custo_lote = q_f * px_a
        pct_alvo_a = pesos_dist[idx_a] * 100.0
        pct_real_a = (custo_lote / total_alocado * 100.0) if total_alocado > 0.0 else pct_alvo_a

        motivos_ap = [f"peso sugerido pela análise: {fmt_num(pct_alvo_a, 1)}%"]
        dt_pct = cand_a["_desc_teto_pct"]
        if dt_pct is not None:
            if dt_pct >= 0:
                motivos_ap.append(f"desconto de {fmt_num(dt_pct, 1)}% frente ao teto")
            else:
                motivos_ap.append(f"{fmt_num(abs(dt_pct), 1)}% acima do teto conservador")
        if cand_a["_eh_novo_fav"] and not modo_manual_ap:
            origem_extra_lbl = cand_a.get("_origem_extra") or "Favoritas"
            motivos_ap.append(f"nova entrada via {origem_extra_lbl}")
        elif (not cand_a["_eh_novo_fav"]) and cand_a["_peso_atual"] < peso_alvo_eq:
            motivos_ap.append(f"rebalanceamento (peso atual {fmt_num(cand_a['_peso_atual'], 1)}%)")
        ifr_a = cand_a.get("ifr_14")
        if ifr_a is not None and 30.0 <= float(ifr_a) <= 48.0:
            motivos_ap.append(f"IFR favorável ({fmt_num(ifr_a, 1)})")
        elif ifr_a is not None and float(ifr_a) >= 70.0:
            motivos_ap.append(f"IFR esticado ({fmt_num(ifr_a, 1)}) reduziu peso")
        if cand_a.get("eh_value_trap") or str(cand_a.get("veredito", "")).startswith(("🔴 Crítico", "🟣 Esticado", "🟡 Regular (Acima")):
            motivos_ap.append("fração reduzida pelo alerta do veredito")
        motivos_ap.append(f"Score {fmt_num(cand_a['_sc_ativo'], 1)}/100")

        teto_a = cand_a.get("preco_teto_modelo")
        teto_a_txt = f"R$ {fmt_num(teto_a)}" if (teto_a and float(teto_a) > 0) else "—"
        sugestoes_finais.append({
            "cand": cand_a,
            "qtd": q_f,
            "custo": custo_lote,
            "pct_alvo": pct_alvo_a,
            "pct_real": pct_real_a,
            "teto_txt": teto_a_txt,
            "motivo": "; ".join(motivos_ap).capitalize() + ".",
        })

    return {
        "cands_ranqueados": cands_ranqueados,
        "compraveis": compraveis,
        "nao_compraveis_m": nao_compraveis_m,
        "menor_px": min(float(c["cotacao"]) for c in cands_ranqueados),
        "sugestoes_finais": sugestoes_finais,
        "total_alocado": total_alocado,
        "saldo_restante": saldo_restante,
        "sem_lote_m": sem_lote_m,
    }