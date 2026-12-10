"""Lógica de consolidação de carteira, preço médio, impostos, proventos e rebalanceamento."""

from datetime import date, timedelta
import math
import re

import pandas as pd

from modules.ranking_filtros import _norm_txt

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