"""Motor de apuração para Declaração de Imposto de Renda (IRPF) estilo Copia e Cola + Excel."""

from __future__ import annotations

from datetime import date, timedelta
import io
import re
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
import pandas as pd

from modules.carteira import _calc_ir_cripto_gcap, _eh_renda_fixa, _qtd_ate

_TABELA_IOF_RF = (
    100, 96, 93, 90, 86, 83, 80, 76, 73, 70,
    66, 63, 60, 56, 53, 50, 46, 43, 40, 36,
    33, 30, 26, 23, 20, 16, 13, 10, 6, 3,
)


def _fmt_brl(v: float | None) -> str:
    val = float(v or 0.0)
    neg = val < 0
    s = f"{abs(val):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"-R$ {s}" if neg else f"R$ {s}"


def _fmt_qtd(q: float) -> str:
    qf = float(q or 0.0)
    if abs(qf - round(qf)) < 1e-6:
        return f"{int(round(qf)):,}".replace(",", ".")
    return f"{qf:,.6f}".rstrip("0").rstrip(".").replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_cnpj(cnpj: str | None) -> str:
    d = re.sub(r"\D", "", str(cnpj or ""))
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    return str(cnpj or "").strip() or "Conferir no informe da corretora"


def _classe_normalizada(tipo_ativo: str, ticker: str) -> str:
    ta = str(tipo_ativo or "").strip().upper()
    tk = str(ticker or "").strip().upper()
    if _eh_renda_fixa(ta):
        return "RF"
    if "FII" in ta or "FIAGRO" in ta:
        return "FIIs"
    if "ETF" in ta:
        return "ETFs"
    if "BDR" in ta:
        return "BDRs"
    if "CRIPTO" in ta or tk.endswith("-BRL"):
        return "Criptomoedas"
    return "Ações"


def _grupo_codigo_rf(tipo_ativo: str, ticker: str) -> tuple[str, str, str, bool]:
    ref = f"{tipo_ativo} {ticker}".upper()
    if any(k in ref for k in ("LCI", "LCA", "CRI", "CRA")):
        return ("04", "03", "Título isento de IR (LCI/LCA/CRI/CRA)", True)
    return ("04", "02", "Título tributado (CDB/RDB/Tesouro/Debênture)", False)


def _grupo_codigo_rv(classe: str, ticker: str) -> tuple[str, str, str]:
    tk = str(ticker or "").upper().replace("-BRL", "")
    if classe == "FIIs":
        return ("07", "03", "Fundos de Investimento Imobiliário (FII)")
    if classe == "ETFs":
        return ("07", "09", "Demais Fundos de Índice de Mercado (ETF)")
    if classe == "BDRs":
        return ("04", "04", "Ativos negociados em Bolsa no Brasil (BDRs)")
    if classe == "Criptomoedas":
        if tk == "BTC":
            return ("08", "01", "Criptoativo Bitcoin (BTC)")
        if tk in ("USDT", "USDC", "BRLA", "DAI", "BUSD", "TUSD"):
            return ("08", "03", "Criptoativos - Stablecoins")
        if tk in ("ETH", "SOL", "ADA", "DOT", "AVAX", "MATIC", "POL", "XRP", "LTC", "BNB"):
            return ("08", "02", "Demais criptoativos (Altcoins)")
        return ("08", "99", "Outros criptoativos")
    return ("03", "01", "Ações (inclusive as listadas em bolsa)")


def anos_base_disponiveis(lancamentos: list[dict], ano_atual: int) -> list[int]:
    anos: set[int] = {ano_atual, ano_atual - 1}
    for l in lancamentos or []:
        dt = pd.to_datetime(l.get("data"), errors="coerce")
        if not pd.isna(dt) and 2000 <= dt.year <= ano_atual:
            anos.add(int(dt.year))
    return sorted(anos, reverse=True)


def _posicao_rv_ate(lancs_rv: list[dict], dt_lim: pd.Timestamp) -> dict[str, dict]:
    ordenados = sorted(
        (l for l in lancs_rv if not pd.isna(pd.to_datetime(l.get("data"), errors="coerce"))),
        key=lambda x: (str(x.get("data") or "")[:10], 0 if x.get("tipo", "C") == "C" else 1),
    )
    pos: dict[str, dict] = {}
    for l in ordenados:
        dt = pd.to_datetime(l.get("data")).normalize()
        if dt > dt_lim:
            break
        tk = str(l.get("ticker") or "").strip().upper()
        if not tk:
            continue
        if tk not in pos:
            pos[tk] = {
                "qtd": 0.0,
                "custo": 0.0,
                "pm": 0.0,
                "tipo_ativo": str(l.get("tipo_ativo") or "Ações"),
                "classe": _classe_normalizada(str(l.get("tipo_ativo") or ""), tk),
            }
        p = pos[tk]
        q_op = max(0.0, float(l.get("qtd") or 0.0))
        pr_op = max(0.0, float(l.get("preco") or 0.0))
        if l.get("tipo", "C") == "C":
            p["qtd"] += q_op
            p["custo"] += q_op * pr_op
            p["pm"] = (p["custo"] / p["qtd"]) if p["qtd"] > 0 else 0.0
        else:
            q_v = min(p["qtd"], q_op)
            p["qtd"] -= q_v
            p["custo"] = p["qtd"] * p["pm"]
            if p["qtd"] <= 1e-8:
                p["qtd"] = 0.0
                p["custo"] = 0.0
    return pos


def _lotes_rf_ativos_em(lancs_rf: list[dict], dt_lim: pd.Timestamp) -> list[dict]:
    itens = sorted(
        (l for l in lancs_rf if not pd.isna(pd.to_datetime(l.get("data"), errors="coerce"))),
        key=lambda x: (str(x.get("data") or "")[:10], 0 if x.get("tipo", "C") == "C" else 1),
    )
    ativos: list[dict] = []
    for l in itens:
        dt = pd.to_datetime(l.get("data")).normalize()
        if dt > dt_lim:
            break
        tk = str(l.get("ticker") or "").strip()
        inst = str(l.get("instituicao") or "").strip()
        val_op = max(0.0, float(l.get("qtd") or 0.0) * float(l.get("preco") or 0.0))
        if val_op <= 0:
            continue
        if l.get("tipo", "C") == "C":
            ativos.append({
                "ticker": tk,
                "instituicao": inst,
                "tipo_ativo": str(l.get("tipo_ativo") or "Renda Fixa"),
                "indexador": str(l.get("indexador") or "CDI"),
                "taxa": float(l.get("taxa") if l.get("taxa") is not None else 100.0),
                "vencimento": str(l.get("vencimento") or "")[:10],
                "valor": val_op,
            })
        else:
            rest = val_op
            for lt in ativos:
                if rest <= 1e-6:
                    break
                if lt["ticker"].upper() == tk.upper() and lt["valor"] > 0:
                    abat = min(lt["valor"], rest)
                    lt["valor"] -= abat
                    rest -= abat
    return [a for a in ativos if a["valor"] > 0.01]


def _dias_uteis_aprox_irpf(dt_a: pd.Timestamp, dt_b: pd.Timestamp, serie_cdi: pd.Series | None = None) -> int:
    if dt_b <= dt_a:
        return 0
    if serie_cdi is not None and not serie_cdi.empty:
        dt_max = serie_cdi.index.max().normalize()
        sub = serie_cdi[(serie_cdi.index >= dt_a) & (serie_cdi.index < dt_b)]
        du_hist = int(len(sub))
        if dt_b <= dt_max + timedelta(days=1):
            return du_hist
        ini_ext = max(dt_a, dt_max + timedelta(days=1))
        du_ext = int(len(pd.bdate_range(ini_ext, dt_b - timedelta(days=1)))) if ini_ext < dt_b else 0
        return du_hist + du_ext
    return int(len(pd.bdate_range(dt_a, dt_b - timedelta(days=1))))


def _fator_curva_rf_irpf(
    idx_code: str,
    taxa: float,
    dt_a: pd.Timestamp,
    dt_b: pd.Timestamp,
    serie_cdi: pd.Series | None,
    cdi_aa: float | None,
    serie_ipca: pd.Series | None = None,
) -> float:
    if dt_b <= dt_a:
        return 1.0
    idx_up = str(idx_code or "CDI").strip()
    if idx_up == "CDI":
        pct_cdi = max(0.0, float(taxa)) / 100.0
        if serie_cdi is not None and not serie_cdi.empty:
            sub = serie_cdi[(serie_cdi.index >= dt_a) & (serie_cdi.index < dt_b)]
            if not sub.empty:
                fator = float((1.0 + (sub / 100.0) * pct_cdi).prod())
                dt_max_cdi = serie_cdi.index.max().normalize()
                if cdi_aa and cdi_aa > 0 and dt_b > dt_max_cdi and (dt_b - dt_max_cdi).days > 5:
                    du_rest = _dias_uteis_aprox_irpf(dt_max_cdi + timedelta(days=1), dt_b, None)
                    if du_rest > 0:
                        fator *= (1.0 + (cdi_aa / 100.0) * pct_cdi) ** (du_rest / 252.0)
                return fator
        if cdi_aa and cdi_aa > 0:
            du = _dias_uteis_aprox_irpf(dt_a, dt_b, None)
            return (1.0 + (cdi_aa / 100.0) * pct_cdi) ** (du / 252.0)
        return 1.0
    if idx_up == "CDI+":
        spread_aa = max(0.0, float(taxa)) / 100.0
        fator_dia_sp = (1.0 + spread_aa) ** (1.0 / 252.0)
        if serie_cdi is not None and not serie_cdi.empty:
            sub = serie_cdi[(serie_cdi.index >= dt_a) & (serie_cdi.index < dt_b)]
            if not sub.empty:
                fator = float(((1.0 + (sub / 100.0)) * fator_dia_sp).prod())
                dt_max_cdi = serie_cdi.index.max().normalize()
                if cdi_aa and cdi_aa > 0 and dt_b > dt_max_cdi and (dt_b - dt_max_cdi).days > 5:
                    du_rest = _dias_uteis_aprox_irpf(dt_max_cdi + timedelta(days=1), dt_b, None)
                    if du_rest > 0:
                        fator *= ((1.0 + cdi_aa / 100.0) * (1.0 + spread_aa)) ** (du_rest / 252.0)
                return fator
        if cdi_aa and cdi_aa > 0:
            du = _dias_uteis_aprox_irpf(dt_a, dt_b, None)
            return ((1.0 + cdi_aa / 100.0) * (1.0 + spread_aa)) ** (du / 252.0)
        return 1.0
    if idx_up == "Prefixado":
        du = _dias_uteis_aprox_irpf(dt_a, dt_b, serie_cdi)
        return (1.0 + max(0.0, float(taxa)) / 100.0) ** (du / 252.0)
    if idx_up == "IPCA+":
        du = _dias_uteis_aprox_irpf(dt_a, dt_b, serie_cdi)
        fator_juros = (1.0 + max(0.0, float(taxa)) / 100.0) ** (du / 252.0)
        fator_ipca = 1.0
        if serie_ipca is not None and not serie_ipca.empty:
            ini_jan = pd.Timestamp(year=dt_a.year, month=dt_a.month, day=1)
            sub_ipca = serie_ipca[(serie_ipca.index >= ini_jan) & (serie_ipca.index <= dt_b)]
            for dt_m, val_m in sub_ipca.items():
                ini_m = pd.Timestamp(year=dt_m.year, month=dt_m.month, day=1)
                fim_m = ini_m + pd.offsets.MonthEnd(1) + pd.Timedelta(days=1)
                ov_ini = max(dt_a, ini_m)
                ov_fim = min(dt_b, fim_m)
                if ov_fim > ov_ini:
                    dias_tot_m = max(1, int((fim_m - ini_m).days))
                    dias_ov = int((ov_fim - ov_ini).days)
                    fator_ipca *= (1.0 + (float(val_m) / 100.0)) ** (dias_ov / dias_tot_m)
        return fator_ipca * fator_juros
    return 1.0


def _apurar_resgates_rf_ano(
    lancs_rf: list[dict],
    ano_base: int,
    serie_cdi: pd.Series | None = None,
    cdi_aa: float | None = None,
    serie_ipca: pd.Series | None = None,
) -> tuple[list[dict], list[dict]]:
    """Apura rendimentos de resgates/vendas de Renda Fixa no ano-base (Cód. 06 trib. / Cód. 12 isento)."""
    itens = sorted(
        (l for l in lancs_rf if not pd.isna(pd.to_datetime(l.get("data"), errors="coerce"))),
        key=lambda x: (str(x.get("data") or "")[:10], 0 if str(x.get("tipo") or "C").upper() == "C" else 1),
    )
    if not any(str(l.get("tipo") or "C").upper() != "C" for l in itens):
        return [], []

    s_cdi_n = None
    if serie_cdi is not None and not serie_cdi.empty:
        s_cdi_n = serie_cdi.copy()
        s_cdi_n.index = pd.to_datetime(s_cdi_n.index).normalize()
    s_ipca_n = None
    if serie_ipca is not None and not serie_ipca.empty:
        s_ipca_n = serie_ipca.copy()
        s_ipca_n.index = pd.to_datetime(s_ipca_n.index).normalize()

    lotes_por_tk: dict[str, list[dict]] = {}
    lotes_por_pid: dict[str, list[dict]] = {}
    agrupado: dict[tuple[str, str, bool], dict[str, Any]] = {}

    def _acumular(lt: dict, principal: float, dt_resgate: pd.Timestamp, l_venda: dict):
        if principal <= 0.0 or dt_resgate.year != ano_base:
            return
        eh_isento = bool(lt.get("isento_ir", False)) or _grupo_codigo_rf(lt["tipo_ativo"], lt["ticker"])[3]
        rend_b_exp = float(l_venda.get("rendimento_bruto") or 0.0)
        rend_l_exp = float(l_venda.get("rendimento_liquido") or 0.0)
        ir_exp = float(l_venda.get("irrf") or 0.0)
        if rend_b_exp > 0.0 or rend_l_exp > 0.0:
            gb = rend_b_exp if rend_b_exp > 0.0 else (rend_l_exp + ir_exp)
            imp = ir_exp if ir_exp > 0.0 else max(0.0, gb - rend_l_exp) if rend_l_exp > 0.0 else 0.0
            rl = max(0.0, gb - imp) if not eh_isento else gb
        else:
            dt_ini = lt["data"].normalize()
            dias = int((dt_resgate - dt_ini).days)
            if dias <= 0:
                return
            fator = _fator_curva_rf_irpf(lt["indexador"], lt["taxa"], dt_ini, dt_resgate, s_cdi_n, cdi_aa, s_ipca_n)
            gb = max(0.0, principal * (fator - 1.0))
            if gb <= 0.005:
                return
            if eh_isento:
                imp = 0.0
                rl = gb
            else:
                aliq_iof = float(_TABELA_IOF_RF[dias]) if 0 <= dias < 30 else 0.0
                iof_v = gb * (aliq_iof / 100.0)
                base_ir = max(0.0, gb - iof_v)
                aliq_ir = 0.225 if dias <= 180 else (0.20 if dias <= 360 else (0.175 if dias <= 720 else 0.15))
                ir_v = base_ir * aliq_ir
                imp = iof_v + ir_v
                rl = max(0.0, gb - imp)

        inst = str(l_venda.get("instituicao") or lt.get("instituicao") or "").strip() or "Conferir no informe do banco/corretora"
        tk = str(lt["ticker"]).strip()
        ch = (tk.upper(), inst.upper(), eh_isento)
        if ch not in agrupado:
            agrupado[ch] = {
                "ticker": tk,
                "instituicao": inst,
                "eh_isento": eh_isento,
                "bruto": 0.0,
                "imposto": 0.0,
                "liquido": 0.0,
            }
        agrupado[ch]["bruto"] += gb
        agrupado[ch]["imposto"] += imp
        agrupado[ch]["liquido"] += rl

    for l in itens:
        dt_l = pd.to_datetime(l.get("data")).normalize()
        tk = str(l.get("ticker") or "CDB").strip()
        tk_norm = re.sub(r"[^A-Z0-9]", "", tk.upper())
        pid = str(l.get("pluggy_inv_id") or "").strip()
        val_op = max(0.0, float(l.get("qtd") or 0.0) * float(l.get("preco") or 0.0))
        if val_op <= 0.0:
            continue
        if str(l.get("tipo") or "C").upper() == "C":
            tp_at = str(l.get("tipo_ativo") or "Renda Fixa (CDB)")
            lt_obj = {
                "ticker": tk,
                "tipo_ativo": tp_at,
                "instituicao": str(l.get("instituicao") or "").strip(),
                "indexador": str(l.get("indexador") or "CDI").strip(),
                "taxa": float(l.get("taxa") if l.get("taxa") is not None else 100.0),
                "isento_ir": bool(l.get("isento_ir", _grupo_codigo_rf(tp_at, tk)[3])),
                "data": dt_l,
                "valor": val_op + max(0.0, float(l.get("custos") or 0.0)),
            }
            lotes_por_tk.setdefault(tk_norm, []).append(lt_obj)
            if pid:
                lotes_por_pid.setdefault(pid, []).append(lt_obj)
        else:
            rest = val_op
            if pid and pid in lotes_por_pid:
                for lt in lotes_por_pid[pid]:
                    if rest <= 1e-6:
                        break
                    if lt["valor"] <= 0.0:
                        continue
                    abat = min(lt["valor"], rest)
                    _acumular(lt, abat, dt_l, l)
                    lt["valor"] -= abat
                    rest -= abat
            for lt in lotes_por_tk.get(tk_norm, []):
                if rest <= 1e-6:
                    break
                if lt["valor"] <= 0.0:
                    continue
                abat = min(lt["valor"], rest)
                _acumular(lt, abat, dt_l, l)
                lt["valor"] -= abat
                rest -= abat

    isentos_rf: list[dict] = []
    exclusiva_rf: list[dict] = []
    for entry in sorted(agrupado.values(), key=lambda x: (x["instituicao"].upper(), x["ticker"].upper())):
        if entry["liquido"] <= 0.005:
            continue
        if entry["eh_isento"]:
            isentos_rf.append({
                "codigo": "12",
                "tipo": "Rendimentos de LCI/LCA/CRI/CRA (resgate — est.)",
                "ticker": entry["ticker"],
                "fonte_pagadora": entry["instituicao"],
                "cnpj": "Conferir no informe",
                "valor": round(entry["liquido"], 2),
                "valor_bruto": round(entry["bruto"], 2),
                "irrf": 0.0,
            })
        else:
            exclusiva_rf.append({
                "codigo": "06",
                "tipo": "Rendimentos de aplicações financeiras (resgate RF — est.)",
                "ticker": entry["ticker"],
                "fonte_pagadora": entry["instituicao"],
                "cnpj": "Conferir no informe",
                "valor_liquido": round(entry["liquido"], 2),
                "valor_bruto": round(entry["bruto"], 2),
                "irrf": round(entry["imposto"], 2),
            })
    return isentos_rf, exclusiva_rf


def _apurar_operacoes_ano(lancs_rv: list[dict], ano_base: int) -> tuple[list[dict], list[dict], dict[int, float], dict[int, float]]:
    ordenados = sorted(
        (l for l in lancs_rv if not pd.isna(pd.to_datetime(l.get("data"), errors="coerce"))),
        key=lambda x: (str(x.get("data") or "")[:10], 0 if x.get("tipo", "C") == "C" else 1),
    )
    pos: dict[str, dict] = {}
    compras_dia: set[tuple[str, str]] = set()
    por_mes: dict[int, dict[str, float]] = {
        m: {
            "ac_vendas": 0.0, "ac_res": 0.0,
            "eb_vendas": 0.0, "eb_res": 0.0,
            "cr_vendas": 0.0, "cr_res": 0.0,
            "fii_vendas": 0.0, "fii_res": 0.0,
            "daytrade": 0.0,
        }
        for m in range(1, 13)
    }
    for l in ordenados:
        dt = pd.to_datetime(l.get("data")).normalize()
        dt_s = dt.strftime("%Y-%m-%d")
        tk = str(l.get("ticker") or "").strip().upper()
        if not tk:
            continue
        classe = _classe_normalizada(str(l.get("tipo_ativo") or ""), tk)
        q_op = max(0.0, float(l.get("qtd") or 0.0))
        pr_op = max(0.0, float(l.get("preco") or 0.0))
        custos = max(0.0, float(l.get("custos") or 0.0))
        if tk not in pos:
            pos[tk] = {"qtd": 0.0, "custo": 0.0, "pm": 0.0}
        p = pos[tk]
        if l.get("tipo", "C") == "C":
            p["qtd"] += q_op
            p["custo"] += q_op * pr_op
            p["pm"] = (p["custo"] / p["qtd"]) if p["qtd"] > 0 else 0.0
            compras_dia.add((tk, dt_s))
        else:
            q_v = min(p["qtd"], q_op) if p["qtd"] > 0 else q_op
            val_venda = q_v * pr_op
            custo_venda = q_v * p["pm"]
            res = val_venda - custo_venda - custos
            p["qtd"] = max(0.0, p["qtd"] - q_v)
            p["custo"] = p["qtd"] * p["pm"]
            if dt.year == ano_base:
                bm = por_mes[dt.month]
                if (tk, dt_s) in compras_dia:
                    bm["daytrade"] += 1.0
                if classe == "FIIs":
                    bm["fii_vendas"] += val_venda
                    bm["fii_res"] += res
                elif classe in ("ETFs", "BDRs"):
                    bm["eb_vendas"] += val_venda
                    bm["eb_res"] += res
                elif classe == "Criptomoedas":
                    bm["cr_vendas"] += val_venda
                    bm["cr_res"] += res
                else:
                    bm["ac_vendas"] += val_venda
                    bm["ac_res"] += res

    nomes_mes = ("Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro")
    op_comuns: list[dict] = []
    op_fiis: list[dict] = []
    isento_ac_mes: dict[int, float] = {}
    isento_cr_mes: dict[int, float] = {}
    prej_comum = 0.0
    prej_fii = 0.0
    for m in range(1, 13):
        bm = por_mes[m]
        ac_v, ac_r = bm["ac_vendas"], bm["ac_res"]
        eb_v, eb_r = bm["eb_vendas"], bm["eb_res"]
        cr_v, cr_r = bm["cr_vendas"], bm["cr_res"]
        if ac_v > 0 and ac_v <= 20_000.0 and ac_r > 0:
            isento_ac_mes[m] = ac_r
            res_ac_trib = 0.0
        else:
            res_ac_trib = ac_r
        if cr_v > 0 and cr_v <= 35_000.0 and cr_r > 0:
            isento_cr_mes[m] = cr_r
            ir_cr = 0.0
        else:
            ir_cr = _calc_ir_cripto_gcap(cr_r) if cr_r > 0 else 0.0
        base_com = res_ac_trib + eb_r
        if base_com < 0:
            prej_comum += abs(base_com)
            ir_com = 0.0
        else:
            comp = min(base_com, prej_comum)
            prej_comum -= comp
            ir_com = max(0.0, base_com - comp) * 0.15
        if ac_v > 0 or eb_v > 0 or cr_v > 0:
            op_comuns.append({
                "mes_num": m,
                "mes": nomes_mes[m - 1],
                "vendas_acoes": ac_v,
                "res_acoes": ac_r,
                "isento_acoes_20k": isento_ac_mes.get(m, 0.0),
                "vendas_etf_bdr": eb_v,
                "res_etf_bdr": eb_r,
                "vendas_cripto": cr_v,
                "res_cripto": cr_r,
                "prej_acumulado": prej_comum,
                "ir_estimado": ir_com + ir_cr,
                "alerta_daytrade": int(bm["daytrade"]) > 0,
            })

        fv, fr = bm["fii_vendas"], bm["fii_res"]
        if fr < 0:
            prej_fii += abs(fr)
            ir_fii = 0.0
        else:
            comp_f = min(fr, prej_fii)
            prej_fii -= comp_f
            ir_fii = max(0.0, fr - comp_f) * 0.20
        if fv > 0:
            op_fiis.append({
                "mes_num": m,
                "mes": nomes_mes[m - 1],
                "vendas_fii": fv,
                "resultado_fii": fr,
                "prej_acumulado": prej_fii,
                "ir_estimado": ir_fii,
            })

    return op_comuns, op_fiis, isento_ac_mes, isento_cr_mes


def calcular_relatorio_irpf(
    lancamentos: list[dict],
    ano_base: int,
    pagamentos_map: dict[str, list],
    mapa_cnpj: dict[str, str],
    mapa_nomes: dict[str, str],
    serie_cdi: pd.Series | None = None,
    cdi_aa: float | None = None,
    serie_ipca: pd.Series | None = None,
) -> dict[str, Any]:
    """Calcula todas as fichas do IRPF para um ano-base a partir dos lançamentos e proventos."""
    dt_ant = pd.Timestamp(year=ano_base - 1, month=12, day=31)
    dt_fim = pd.Timestamp(year=ano_base, month=12, day=31)
    lancs_rv = [l for l in (lancamentos or []) if not _eh_renda_fixa(str(l.get("tipo_ativo") or ""))]
    lancs_rf = [l for l in (lancamentos or []) if _eh_renda_fixa(str(l.get("tipo_ativo") or ""))]

    pos_ant = _posicao_rv_ate(lancs_rv, dt_ant)
    pos_fim = _posicao_rv_ate(lancs_rv, dt_fim)
    tks_todos = sorted(set(pos_ant.keys()) | set(pos_fim.keys()))

    bens: list[dict] = []
    for tk in tks_todos:
        pa = pos_ant.get(tk) or {"qtd": 0.0, "custo": 0.0, "pm": 0.0, "classe": "Ações"}
        pf = pos_fim.get(tk) or {"qtd": 0.0, "custo": 0.0, "pm": 0.0, "classe": pa.get("classe", "Ações")}
        if pa["custo"] <= 0.01 and pf["custo"] <= 0.01:
            continue
        classe = str(pf.get("classe") or pa.get("classe") or "Ações")
        grupo, codigo, tipo_lbl = _grupo_codigo_rv(classe, tk)
        cnpj_fmt = _fmt_cnpj(mapa_cnpj.get(tk))
        nome_emp = str(mapa_nomes.get(tk) or tk).strip()
        unid_txt = "ações" if classe == "Ações" else ("cotas" if classe in ("FIIs", "ETFs") else ("BDRs" if classe == "BDRs" else "unidades"))
        if pf["qtd"] > 0:
            disc = (
                f"Em 31/12/{ano_base}, possuía {_fmt_qtd(pf['qtd'])} {unid_txt} de {tk} "
                f"(CNPJ: {cnpj_fmt}), adquiridas a custo médio de {_fmt_brl(pf['pm'])}, "
                f"totalizando {_fmt_brl(pf['custo'])}."
            )
        else:
            disc = (
                f"Posição encerrada em {ano_base} de {tk} ({nome_emp} — CNPJ: {cnpj_fmt}). "
                f"Saldo em 31/12/{ano_base - 1}: {_fmt_qtd(pa['qtd'])} {unid_txt} ({_fmt_brl(pa['custo'])}). "
                f"Saldo em 31/12/{ano_base}: R$ 0,00."
            )
        bens.append({
            "classe": classe,
            "ticker": tk,
            "nome": nome_emp,
            "grupo": grupo,
            "codigo": codigo,
            "tipo": tipo_lbl,
            "localizacao": "105 - Brasil",
            "cnpj": cnpj_fmt,
            "qtd_ant": pa["qtd"],
            "sit_ant": round(float(pa["custo"]), 2),
            "qtd_fim": pf["qtd"],
            "sit_fim": round(float(pf["custo"]), 2),
            "pm_fim": float(pf["pm"]),
            "discriminacao": disc,
        })

    # Renda Fixa agrupada por (ticker, instituicao, tipo_ativo, indexador, taxa, vencimento)
    rf_ant = _lotes_rf_ativos_em(lancs_rf, dt_ant)
    rf_fim = _lotes_rf_ativos_em(lancs_rf, dt_fim)
    mapa_rf: dict[tuple, dict] = {}
    for flag, lista in (("ant", rf_ant), ("fim", rf_fim)):
        for lt in lista:
            ch = (lt["ticker"], lt["instituicao"], lt["tipo_ativo"], lt["indexador"], lt["taxa"], lt["vencimento"])
            if ch not in mapa_rf:
                mapa_rf[ch] = {"meta": lt, "ant": 0.0, "fim": 0.0}
            mapa_rf[ch][flag] += float(lt["valor"])
    for entry in mapa_rf.values():
        lt = entry["meta"]
        grupo, codigo, tipo_lbl, _ = _grupo_codigo_rf(lt["tipo_ativo"], lt["ticker"])
        inst_txt = lt["instituicao"] or "Instituição financeira (conferir informe)"
        venc_txt = f", vencimento {lt['vencimento']}" if lt["vencimento"] else ""
        disc = (
            f"{tipo_lbl} — {lt['ticker']} em {inst_txt}, indexador {lt['indexador']} "
            f"({lt['taxa']:g}){venc_txt}. Custo aplicado em 31/12/{ano_base}: {_fmt_brl(entry['fim'])}."
        )
        bens.append({
            "classe": "Renda Fixa",
            "ticker": lt["ticker"],
            "nome": f"{lt['ticker']} ({inst_txt})",
            "grupo": grupo,
            "codigo": codigo,
            "tipo": tipo_lbl,
            "localizacao": "105 - Brasil",
            "cnpj": "Conferir no informe da corretora/banco",
            "qtd_ant": 1.0 if entry["ant"] > 0 else 0.0,
            "sit_ant": round(entry["ant"], 2),
            "qtd_fim": 1.0 if entry["fim"] > 0 else 0.0,
            "sit_fim": round(entry["fim"], 2),
            "pm_fim": round(entry["fim"], 2),
            "discriminacao": disc,
        })

    # Proventos recebidos no ano-base (dividendos, rendimentos FII e JCP)
    lancs_por_tk: dict[str, list[dict]] = {}
    for l in lancs_rv:
        tk = str(l.get("ticker") or "").strip().upper()
        if tk:
            lancs_por_tk.setdefault(tk, []).append(l)

    isentos: list[dict] = []
    exclusiva: list[dict] = []
    jcp_receber: list[dict] = []
    div_receber: list[dict] = []
    avisos_div50k: list[str] = []
    for tk in sorted(lancs_por_tk.keys()):
        pags = (pagamentos_map or {}).get(tk) or []
        if not pags:
            continue
        lancs_tk = lancs_por_tk[tk]
        classe_tk = _classe_normalizada(str(lancs_tk[0].get("tipo_ativo") or ""), tk)
        cnpj_fmt = _fmt_cnpj(mapa_cnpj.get(tk))
        nome_emp = str(mapa_nomes.get(tk) or tk).strip()
        div_bruto, jcp_bruto, rend_bruto, rend_trib_bruto = 0.0, 0.0, 0.0, 0.0
        div_mes: dict[int, float] = {}
        jcp_rec_ant, jcp_rec_fim = 0.0, 0.0
        div_rec_ant, div_rec_fim = 0.0, 0.0
        for item_p in pags:
            dt_com, dt_pag, valor = item_p[0], item_p[1], item_p[2]
            tp_ev = str(item_p[3] if len(item_p) >= 4 else "div").lower()
            dt_com_ts = pd.Timestamp(dt_com).normalize()
            dt_pag_ts = pd.Timestamp(dt_pag).normalize() if dt_pag is not None else None
            qtd_ev = _qtd_ate(lancs_tk, dt_com_ts, inclusive=True)
            if qtd_ev > 0:
                vb_ev = float(qtd_ev) * float(valor)
                for flag_r, dt_corte in (("ant", dt_ant), ("fim", dt_fim)):
                    if dt_com_ts <= dt_corte and (dt_pag_ts is None or dt_pag_ts > dt_corte):
                        if dt_pag_ts is None and dt_com_ts.year < dt_corte.year - 1:
                            continue
                        if tp_ev == "jcp":
                            yr_eff = dt_pag_ts.year if dt_pag_ts is not None else max(dt_com_ts.year, dt_corte.year)
                            aliq_r = 0.175 if yr_eff >= 2026 else 0.15
                            if flag_r == "ant":
                                jcp_rec_ant += vb_ev * (1.0 - aliq_r)
                            else:
                                jcp_rec_fim += vb_ev * (1.0 - aliq_r)
                        elif tp_ev == "rend_trib":
                            if flag_r == "ant":
                                div_rec_ant += vb_ev * 0.775
                            else:
                                div_rec_fim += vb_ev * 0.775
                        else:
                            if flag_r == "ant":
                                div_rec_ant += vb_ev
                            else:
                                div_rec_fim += vb_ev
            if dt_pag is None:
                continue
            dt_pag_ts = pd.Timestamp(dt_pag)
            if dt_pag_ts.year != ano_base:
                continue
            qtd = _qtd_ate(lancs_tk, pd.Timestamp(dt_com), inclusive=True)
            if qtd <= 0:
                continue
            vb = float(qtd) * float(valor)
            if tp_ev == "jcp":
                jcp_bruto += vb
            elif tp_ev == "rend_trib":
                rend_trib_bruto += vb
            elif classe_tk == "FIIs":
                rend_bruto += vb
            else:
                div_bruto += vb
                if ano_base >= 2026:
                    div_mes[dt_pag_ts.month] = div_mes.get(dt_pag_ts.month, 0.0) + vb
        if div_bruto > 0.005:
            ir_div_ex = 0.0
            if ano_base >= 2026:
                for m_d, v_md in div_mes.items():
                    if v_md > 50_000.0:
                        ir_div_ex += v_md * 0.10
                        avisos_div50k.append(f"{tk} (mês {m_d:02d}/{ano_base}: {_fmt_brl(v_md)})")
            isentos.append({
                "codigo": "09",
                "tipo": "Lucros e dividendos recebidos",
                "ticker": tk,
                "fonte_pagadora": nome_emp,
                "cnpj": cnpj_fmt,
                "valor": round(div_bruto - ir_div_ex, 2),
                "valor_bruto": round(div_bruto, 2),
                "irrf": round(ir_div_ex, 2),
            })
        if rend_bruto > 0.005:
            isentos.append({
                "codigo": "26",
                "tipo": "Outros (Rendimentos de FIIs / Fiagros)",
                "ticker": tk,
                "fonte_pagadora": nome_emp,
                "cnpj": cnpj_fmt,
                "valor": round(rend_bruto, 2),
                "valor_bruto": round(rend_bruto, 2),
                "irrf": 0.0,
            })
        if jcp_bruto > 0.005:
            aliq_jcp = 0.175 if ano_base >= 2026 else 0.15
            irrf_jcp = jcp_bruto * aliq_jcp
            exclusiva.append({
                "codigo": "10",
                "tipo": "Juros sobre Capital Próprio (JCP)",
                "ticker": tk,
                "fonte_pagadora": nome_emp,
                "cnpj": cnpj_fmt,
                "valor_liquido": round(jcp_bruto - irrf_jcp, 2),
                "valor_bruto": round(jcp_bruto, 2),
                "irrf": round(irrf_jcp, 2),
            })
        if rend_trib_bruto > 0.005:
            irrf_rt = round(rend_trib_bruto * 0.225, 2)
            exclusiva.append({
                "codigo": "99",
                "tipo": "Outros (Rendimento Tributado / Atualização)",
                "ticker": tk,
                "fonte_pagadora": nome_emp,
                "cnpj": cnpj_fmt,
                "valor_liquido": round(rend_trib_bruto - irrf_rt, 2),
                "valor_bruto": round(rend_trib_bruto, 2),
                "irrf": irrf_rt,
            })
        if jcp_rec_ant > 0.005 or jcp_rec_fim > 0.005:
            jcp_receber.append({
                "grupo": "99",
                "codigo": "07",
                "produto": nome_emp,
                "ticker": tk,
                "cnpj": cnpj_fmt,
                "qtd": 1,
                "sit_ant": round(jcp_rec_ant, 2),
                "sit_fim": round(jcp_rec_fim, 2),
                "discriminacao": f"JSCP creditados mas ainda não pagos em {ano_base} da empresa {nome_emp} (CNPJ: {cnpj_fmt}).",
            })
        if div_rec_ant > 0.005 or div_rec_fim > 0.005:
            tp_rec_lbl = "RENDIMENTO" if classe_tk == "FIIs" else "DIVIDENDO"
            txt_rec_lbl = "Rendimentos" if classe_tk == "FIIs" else "Dividendos"
            div_receber.append({
                "grupo": "99",
                "codigo": "99",
                "produto": nome_emp,
                "ticker": tk,
                "tipo": tp_rec_lbl,
                "cnpj": cnpj_fmt,
                "qtd": 1,
                "sit_ant": round(div_rec_ant, 2),
                "sit_fim": round(div_rec_fim, 2),
                "discriminacao": f"{txt_rec_lbl} creditados mas ainda não pagos em {ano_base} da empresa {nome_emp} (CNPJ: {cnpj_fmt}).",
            })

    isentos_rf, exclusiva_rf = _apurar_resgates_rf_ano(lancs_rf, ano_base, serie_cdi, cdi_aa, serie_ipca)
    if isentos_rf:
        isentos.extend(isentos_rf)
    if exclusiva_rf:
        exclusiva.extend(exclusiva_rf)

    op_comuns, op_fiis, isento_ac_mes, isento_cr_mes = _apurar_operacoes_ano(lancs_rv, ano_base)
    tot_isento_ac = sum(isento_ac_mes.values())
    if tot_isento_ac > 0.005:
        isentos.append({
            "codigo": "20",
            "tipo": "Ganhos líquidos em ações (vendas ≤ R$ 20.000/mês)",
            "ticker": "CARTEIRA",
            "fonte_pagadora": "Operações no mercado à vista (B3)",
            "cnpj": "—",
            "valor": round(tot_isento_ac, 2),
            "valor_bruto": round(tot_isento_ac, 2),
            "irrf": 0.0,
        })
    tot_isento_cr = sum(isento_cr_mes.values())
    if tot_isento_cr > 0.005:
        isentos.append({
            "codigo": "05",
            "tipo": "Ganho de capital isento em cripto (vendas ≤ R$ 35.000/mês)",
            "ticker": "CRIPTO",
            "fonte_pagadora": "Operações com criptoativos",
            "cnpj": "—",
            "valor": round(tot_isento_cr, 2),
            "valor_bruto": round(tot_isento_cr, 2),
            "irrf": 0.0,
        })

    return {
        "ano_base": ano_base,
        "exercicio": ano_base + 1,
        "bens": bens,
        "jcp_receber": jcp_receber,
        "div_receber": div_receber,
        "isentos": isentos,
        "exclusiva": exclusiva,
        "op_comuns": op_comuns,
        "op_fiis": op_fiis,
        "avisos_div50k": avisos_div50k,
        "totais": {
            "bens_ant": round(sum(b["sit_ant"] for b in bens), 2),
            "bens_fim": round(sum(b["sit_fim"] for b in bens), 2),
            "prov_rec_ant": round(sum(x["sit_ant"] for x in jcp_receber) + sum(x["sit_ant"] for x in div_receber), 2),
            "prov_rec_fim": round(sum(x["sit_fim"] for x in jcp_receber) + sum(x["sit_fim"] for x in div_receber), 2),
            "isentos": round(sum(i["valor"] for i in isentos), 2),
            "exclusiva": round(sum(e["valor_liquido"] for e in exclusiva), 2),
            "ir_comuns": round(sum(o["ir_estimado"] for o in op_comuns), 2),
            "ir_fiis": round(sum(o["ir_estimado"] for o in op_fiis), 2),
        },
    }


def gerar_texto_irpf_completo(rel: dict[str, Any]) -> str:
    """Gera texto estruturado pronto para copiar e colar no programa da Receita Federal."""
    ano = rel["ano_base"]
    ex = rel["exercicio"]
    linhas = [
        f"DECLARAÇÃO IRPF {ex} — ANO-BASE {ano} (TEXTO PRONTO COPIA E COLA)",
        "=" * 72,
        "ATENÇÃO: É de responsabilidade exclusiva do usuário a conferência dos dados",
        "disponibilizados. Esta ferramenta não substitui um profissional qualificado.",
        "",
        "RESUMO GERAL:",
        f"- Bens e Direitos em 31/12/{ano - 1}: {_fmt_brl(rel['totais']['bens_ant'])}",
        f"- Bens e Direitos em 31/12/{ano}: {_fmt_brl(rel['totais']['bens_fim'])}",
        f"- JCP/Dividendos a Receber (Grupo 99) em 31/12/{ano}: {_fmt_brl(rel['totais'].get('prov_rec_fim', 0.0))}",
        f"- Rendimentos Isentos e Não Tributáveis: {_fmt_brl(rel['totais']['isentos'])}",
        f"- Rendimentos Sujeitos à Tributação Exclusiva (JCP / RF líq.): {_fmt_brl(rel['totais']['exclusiva'])}",
        "",
        "1) BENS E DIREITOS",
        "-" * 72,
    ]
    for b in rel["bens"]:
        linhas.extend([
            f"[{b['ticker']}] Grupo {b['grupo']} | Código {b['codigo']} — {b['tipo']}",
            f"CNPJ: {b['cnpj']} | Situação em 31/12/{ano - 1}: {_fmt_brl(b['sit_ant'])} | Situação em 31/12/{ano}: {_fmt_brl(b['sit_fim'])}",
            f"Descrição: {b['discriminacao']}",
            "",
        ])
    if rel.get("jcp_receber"):
        linhas.extend(["1B) GRUPO 99 / CÓDIGO 07 — JUROS SOBRE CAPITAL PRÓPRIO A RECEBER", "-" * 72])
        for j in rel["jcp_receber"]:
            linhas.extend([
                f"[{j['ticker']}] {j['produto']} | CNPJ: {j['cnpj']} | 31/12/{ano - 1}: {_fmt_brl(j['sit_ant'])} | 31/12/{ano}: {_fmt_brl(j['sit_fim'])}",
                f"Descrição: {j['discriminacao']}",
                "",
            ])
    if rel.get("div_receber"):
        linhas.extend(["1C) GRUPO 99 / CÓDIGO 99 — DIVIDENDOS / RENDIMENTOS A RECEBER", "-" * 72])
        for d in rel["div_receber"]:
            linhas.extend([
                f"[{d['ticker']}] {d['produto']} ({d['tipo']}) | CNPJ: {d['cnpj']} | 31/12/{ano - 1}: {_fmt_brl(d['sit_ant'])} | 31/12/{ano}: {_fmt_brl(d['sit_fim'])}",
                f"Descrição: {d['discriminacao']}",
                "",
            ])
    linhas.extend(["2) RENDIMENTOS ISENTOS E NÃO TRIBUTÁVEIS", "-" * 72])
    for i in rel["isentos"]:
        linhas.append(f"Código {i['codigo']} | {i['ticker']} — {i['fonte_pagadora']} | CNPJ: {i['cnpj']} | Valor: {_fmt_brl(i['valor'])}")
    linhas.extend(["", "3) RENDIMENTOS SUJEITOS À TRIBUTAÇÃO EXCLUSIVA / DEFINITIVA", "-" * 72])
    for e in rel["exclusiva"]:
        linhas.append(
            f"Código {e['codigo']} | {e['ticker']} — {e['fonte_pagadora']} | CNPJ: {e['cnpj']} | "
            f"Líquido: {_fmt_brl(e['valor_liquido'])} (Bruto: {_fmt_brl(e['valor_bruto'])} | IRRF: {_fmt_brl(e['irrf'])})"
        )
    linhas.extend(["", "4) OPERAÇÕES COMUNS / DAY TRADE (MENSAL)", "-" * 72])
    for o in rel["op_comuns"]:
        linhas.append(
            f"{o['mes']}/{ano} | Vendas Ações: {_fmt_brl(o['vendas_acoes'])} (Res.: {_fmt_brl(o['res_acoes'])}) | "
            f"ETF/BDR: {_fmt_brl(o['vendas_etf_bdr'])} (Res.: {_fmt_brl(o['res_etf_bdr'])}) | "
            f"Cripto: {_fmt_brl(o['vendas_cripto'])} (Res.: {_fmt_brl(o['res_cripto'])}) | IR est.: {_fmt_brl(o['ir_estimado'])}"
        )
    linhas.extend(["", "5) OPERAÇÕES EM FII OU FIAGRO (MENSAL)", "-" * 72])
    for o in rel["op_fiis"]:
        linhas.append(
            f"{o['mes']}/{ano} | Vendas: {_fmt_brl(o['vendas_fii'])} | Resultado: {_fmt_brl(o['resultado_fii'])} | "
            f"Prej. acum.: {_fmt_brl(o['prej_acumulado'])} | IR est. (20%): {_fmt_brl(o['ir_estimado'])}"
        )
    return "\n".join(linhas)


def gerar_excel_irpf_bytes(rel: dict[str, Any]) -> bytes:
    """Gera planilha Excel (.xlsx) no padrão visual do Investidor10, mantendo cada ficha em sua aba."""
    ano = rel["ano_base"]
    wb = openpyxl.Workbook()
    fill_banner = PatternFill(start_color="0F2942", end_color="0F2942", fill_type="solid")
    fill_hdr = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    fill_zebra = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    font_banner = Font(color="FFFFFF", bold=True, size=12)
    font_aviso = Font(color="475569", italic=True, size=9)
    font_hdr = Font(color="FFFFFF", bold=True, size=10)
    borda_f = Border(bottom=Side(style="thin", color="CBD5E1"))
    fmt_moeda = '"R$" #,##0.00;-"R$" #,##0.00;"-"'
    aviso_txt = "Atenção! É de responsabilidade exclusiva do usuário a conferência dos dados disponibilizados. Esta ferramenta não substitui a consulta a um profissional qualificado."

    def _escrever_bloco(ws, titulo_bloco: str, headers: list[str], rows: list[list[Any]], cols_brl: set[int] | None = None, cols_qtd: set[int] | None = None, primeiro: bool = False):
        if not primeiro:
            ws.append([])
            ws.append([])
        r_ban = ws.max_row + 1 if not (primeiro and ws.max_row == 1 and ws.cell(1, 1).value is None) else 1
        ws.cell(row=r_ban, column=1, value=titulo_bloco)
        ws.merge_cells(start_row=r_ban, start_column=1, end_row=r_ban, end_column=len(headers))
        for ci in range(1, len(headers) + 1):
            c = ws.cell(row=r_ban, column=ci)
            c.fill = fill_banner
            c.font = font_banner
            c.alignment = Alignment(vertical="center", horizontal="left")
        ws.row_dimensions[r_ban].height = 24

        r_av = r_ban + 1
        ws.cell(row=r_av, column=1, value=aviso_txt)
        ws.merge_cells(start_row=r_av, start_column=1, end_row=r_av, end_column=len(headers))
        ws.cell(row=r_av, column=1).font = font_aviso
        ws.append([])

        r_hdr = ws.max_row + 1
        for ci, h in enumerate(headers, start=1):
            c = ws.cell(row=r_hdr, column=ci, value=h)
            c.fill = fill_hdr
            c.font = font_hdr
            c.alignment = Alignment(vertical="center", horizontal="right" if (cols_brl and ci in cols_brl) else "left", wrap_text=True)
        ws.row_dimensions[r_hdr].height = 22

        for idx_l, r in enumerate(rows):
            r_cur = r_hdr + 1 + idx_l
            for ci, val in enumerate(r, start=1):
                c = ws.cell(row=r_cur, column=ci, value=val)
                h_lbl = headers[ci - 1]
                eh_desc = h_lbl.startswith(("Descrição", "Discriminação"))
                c.alignment = Alignment(
                    vertical="center",
                    horizontal="right" if (cols_brl and ci in cols_brl) else ("center" if (cols_qtd and ci in cols_qtd) else "left"),
                    wrap_text=eh_desc,
                )
                c.border = borda_f
                if idx_l % 2 == 1:
                    c.fill = fill_zebra
                if cols_brl and ci in cols_brl and isinstance(val, (int, float)):
                    c.number_format = fmt_moeda

    def _ajustar_larguras(ws, headers: list[str], larg_extra: dict[str, int] | None = None):
        for ci, h in enumerate(headers, start=1):
            col_l = openpyxl.utils.get_column_letter(ci)
            if larg_extra and h in larg_extra:
                ws.column_dimensions[col_l].width = larg_extra[h]
            elif h.startswith(("Descrição", "Discriminação")):
                ws.column_dimensions[col_l].width = 64
            elif any(k in h for k in ("Empresa", "Produto", "Fonte", "Tipo")):
                ws.column_dimensions[col_l].width = 30
            elif "CNPJ" in h:
                ws.column_dimensions[col_l].width = 21
            else:
                ws.column_dimensions[col_l].width = max(14, min(26, len(h) + 4))

    ws_res = wb.active
    ws_res.title = "Resumo"
    _escrever_bloco(
        ws_res,
        f"RESUMO DA DECLARAÇÃO IRPF {rel['exercicio']} — ANO-BASE {ano}",
        ["Ficha / Indicador", "Valor"],
        [
            ["Ano-base", ano],
            ["Exercício (Declaração)", rel["exercicio"]],
            [f"Bens e Direitos em 31/12/{ano - 1}", rel["totais"]["bens_ant"]],
            [f"Bens e Direitos em 31/12/{ano}", rel["totais"]["bens_fim"]],
            [f"JCP / Dividendos a Receber (Grupo 99) em 31/12/{ano}", rel["totais"].get("prov_rec_fim", 0.0)],
            ["Rendimentos Isentos e Não Tributáveis", rel["totais"]["isentos"]],
            ["Tributação Exclusiva (JCP / RF líquido)", rel["totais"]["exclusiva"]],
            ["IR Estimado — Operações Comuns / Cripto", rel["totais"]["ir_comuns"]],
            ["IR Estimado — Operações em FIIs", rel["totais"]["ir_fiis"]],
        ],
        cols_brl=None,
        primeiro=True,
    )
    for r_brl in range(6, 13):
        ws_res.cell(row=r_brl, column=2).number_format = fmt_moeda
        ws_res.cell(row=r_brl, column=2).alignment = Alignment(vertical="center", horizontal="right")
    _ajustar_larguras(ws_res, ["Ficha / Indicador", "Valor"], {"Ficha / Indicador": 48, "Valor": 22})

    ws_b = wb.create_sheet("Bens e Direitos")
    hdr_bens = ["Empresa", "CNPJ", "Código", "Qde", f"Situação em 31/12/{ano - 1}", f"Situação em 31/12/{ano}", f"Descrição do ano-base {ano}"]
    grupos_bens: dict[tuple[str, str, str], list[dict]] = {}
    for b in rel["bens"]:
        grupos_bens.setdefault((b["grupo"], b["codigo"], b["tipo"]), []).append(b)
    if not grupos_bens:
        _escrever_bloco(ws_b, "BENS E DIREITOS", hdr_bens, [], cols_brl={5, 6}, cols_qtd={4}, primeiro=True)
    else:
        for idx_g, ((gr, cd, tp), itens_g) in enumerate(sorted(grupos_bens.items())):
            rows_g = [[it["nome"], it["cnpj"], it["ticker"], it["qtd_fim"], it["sit_ant"], it["sit_fim"], it["discriminacao"]] for it in itens_g]
            _escrever_bloco(
                ws_b,
                f"BENS E DIREITOS / GRUPO {gr} / Código {cd} - {tp}",
                hdr_bens,
                rows_g,
                cols_brl={5, 6},
                cols_qtd={4},
                primeiro=(idx_g == 0),
            )
    _ajustar_larguras(ws_b, hdr_bens, {"Código": 12, "Qde": 12})

    ws_g99 = wb.create_sheet("Proventos a Receber (G99)")
    hdr_j = ["Produto", "CNPJ", "Código", "Qde", f"Situação em 31/12/{ano - 1}", f"Situação em 31/12/{ano}", f"Descrição do ano-base {ano}"]
    rows_j = [[j["produto"], j["cnpj"], j["ticker"], j["qtd"], j["sit_ant"], j["sit_fim"], j["discriminacao"]] for j in rel.get("jcp_receber", [])]
    _escrever_bloco(
        ws_g99,
        "Grupo 99 - Outros Bens e Direitos / Código 07 - Juros sobre Capital Próprio a receber",
        hdr_j,
        rows_j,
        cols_brl={5, 6},
        cols_qtd={4},
        primeiro=True,
    )
    hdr_d = ["Produto", "CNPJ", "Tipo", "Qde", f"Situação em 31/12/{ano - 1}", f"Situação em 31/12/{ano}", f"Descrição do ano-base {ano}"]
    rows_d = [[d["produto"], d["cnpj"], d["tipo"], d["qtd"], d["sit_ant"], d["sit_fim"], d["discriminacao"]] for d in rel.get("div_receber", [])]
    _escrever_bloco(
        ws_g99,
        "Grupo 99 - Outros Bens e Direitos / Código 99 - Outros bens e direitos (Dividendos/Rend. a receber)",
        hdr_d,
        rows_d,
        cols_brl={5, 6},
        cols_qtd={4},
        primeiro=False,
    )
    _ajustar_larguras(ws_g99, hdr_j, {"Código": 14, "Qde": 10})

    ws_i = wb.create_sheet("Rendimentos Isentos")
    hdr_i = ["Código", "Tipo", "Ticker", "Fonte Pagadora", "CNPJ", "Valor Recebido"]
    _escrever_bloco(
        ws_i,
        f"RENDIMENTOS ISENTOS E NÃO TRIBUTÁVEIS — ANO-BASE {ano}",
        hdr_i,
        [[i["codigo"], i["tipo"], i["ticker"], i["fonte_pagadora"], i["cnpj"], i["valor"]] for i in rel["isentos"]],
        cols_brl={6},
        primeiro=True,
    )
    _ajustar_larguras(ws_i, hdr_i, {"Código": 10, "Ticker": 12, "Valor Recebido": 18})

    ws_e = wb.create_sheet("Tributacao Exclusiva")
    hdr_e = ["Código", "Tipo", "Ticker", "Fonte Pagadora", "CNPJ", "Valor Bruto", "IRRF Estimado", "Valor Líquido"]
    _escrever_bloco(
        ws_e,
        f"RENDIMENTOS SUJEITOS À TRIBUTAÇÃO EXCLUSIVA / DEFINITIVA — ANO-BASE {ano}",
        hdr_e,
        [[e["codigo"], e["tipo"], e["ticker"], e["fonte_pagadora"], e["cnpj"], e["valor_bruto"], e["irrf"], e["valor_liquido"]] for e in rel["exclusiva"]],
        cols_brl={6, 7, 8},
        primeiro=True,
    )
    _ajustar_larguras(ws_e, hdr_e, {"Código": 10, "Ticker": 12})

    ws_o = wb.create_sheet("Operacoes Mensais")
    hdr_o = ["Categoria", "Mês", "Vendas Ações", "Res. Ações", "Vendas ETF/BDR/FII", "Res. ETF/BDR/FII", "Vendas Cripto", "Res. Cripto", "Prejuízo Acum.", "IR Estimado"]
    rows_op: list[list[Any]] = []
    for o in rel["op_comuns"]:
        rows_op.append(["Comuns/Cripto", f"{o['mes']}/{ano}", o["vendas_acoes"], o["res_acoes"], o["vendas_etf_bdr"], o["res_etf_bdr"], o["vendas_cripto"], o["res_cripto"], o["prej_acumulado"], o["ir_estimado"]])
    for o in rel["op_fiis"]:
        rows_op.append(["FII/Fiagro", f"{o['mes']}/{ano}", 0.0, 0.0, o["vendas_fii"], o["resultado_fii"], 0.0, 0.0, o["prej_acumulado"], o["ir_estimado"]])
    _escrever_bloco(
        ws_o,
        f"OPERAÇÕES COMUNS, CRIPTO E FIIs (APURAÇÃO MENSAL) — ANO-BASE {ano}",
        hdr_o,
        rows_op,
        cols_brl={3, 4, 5, 6, 7, 8, 9, 10},
        primeiro=True,
    )
    _ajustar_larguras(ws_o, hdr_o)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()