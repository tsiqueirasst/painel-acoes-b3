"""Interface Streamlit para a aba de Gastos & Despesas (Cartão via Open Finance + Pix/Manuais)."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

from modules.gastos_cartao import (
    BRT,
    CATEGORIAS_GASTOS,
    CORES_CATEGORIAS,
    FORMAS_PAGAMENTO,
    ICONES_CATEGORIAS,
    _CORES_FORMAS,
    aplicar_recorrentes_no_mes,
    buscar_transacoes_cartao_pluggy,
    calcular_competencia_fatura,
    categorizar_gasto,
    chave_fatura_tx,
    ciclo_fatura_texto,
    consolidar_antecipacoes_df,
    criar_fig_categorias_barras,
    criar_fig_categorias_pizza,
    criar_fig_evolucao_mensal,
    criar_fig_formas_pagamento,
    criar_fig_orcamento,
    criar_fig_por_dia,
    criar_fig_top_estabelecimentos,
    criar_fig_treemap,
    eh_boleto_transacao,
    eh_pix_cartao_transacao,
    eh_pix_proprio_transacao,
    eh_pix_transacao,
    fmt_brl,
    html_legenda_resumo_donut,
    mapa_cores_categorias,
    mapa_icones_categorias,
    mesclar_transacoes_of,
    normalizar_categorias_custom,
    normalizar_lista_recorrentes,
    normalizar_lista_transacoes,
    normalizar_recorrente,
    normalizar_transacao,
    todas_categorias,
    valor_efetivo_tx,
)

_GC_PLOT_CFG = {"displayModeBar": False}

_GC_GRAFICOS_CSS = """<style>
div[class*="st-key-gc_card_"] {
    background: radial-gradient(125% 110% at 50% 0%, rgba(16, 39, 71, 0.94) 0%, rgba(9, 21, 41, 0.98) 100%) !important;
    border: 1px solid rgba(72, 138, 218, 0.45) !important;
    border-radius: 16px !important;
    padding: 16px 20px 14px 20px !important;
    box-shadow: 0 8px 28px rgba(2, 8, 20, 0.48), inset 0 1px 0 rgba(147, 197, 253, 0.12) !important;
    margin-bottom: 14px !important;
    box-sizing: border-box !important;
    overflow: hidden !important;
}
div[class*="st-key-gc_card_"] > div[data-testid="stVerticalBlock"],
div[class*="st-key-gc_card_"] div[data-testid="stVerticalBlock"] {
    gap: 0.30rem !important;
}
div[class*="st-key-gc_card_"] .modebar-container,
div[class*="st-key-gc_card_"] .modebar,
div[class*="st-key-gc_card_"] .tv-measure-pill-btn {
    display: none !important;
    visibility: hidden !important;
    pointer-events: none !important;
}
div[class*="st-key-gc_card_"] div[data-testid="stRadio"] {
    margin: 0 0 2px 0 !important;
}
div[class*="st-key-gc_card_"] div[data-testid="stRadio"] > div[role="radiogroup"] {
    gap: 14px !important;
    flex-wrap: wrap !important;
}
div[class*="st-key-gc_card_"] div[data-testid="stRadio"] label {
    padding: 0 !important;
    margin: 0 !important;
    gap: 6px !important;
    align-items: center !important;
}
div[class*="st-key-gc_card_"] div[data-testid="stRadio"] label p {
    font-size: 13px !important;
    color: #cbd5e1 !important;
    font-weight: 500 !important;
    line-height: 1.2 !important;
}
div[class*="st-key-gc_card_"] div[data-testid="stRadio"] label > div:first-child {
    width: 11px !important;
    height: 11px !important;
    min-width: 11px !important;
}
div[class*="st-key-gc_card_pz"],
div[class*="st-key-gc_card_bar_cat"] {
    min-height: 416px !important;
}
div[class*="st-key-gc_card_ev"],
div[class*="st-key-gc_card_formas"] {
    min-height: 406px !important;
}
div[class*="st-key-gc_card_dia"],
div[class*="st-key-gc_card_top_est"] {
    min-height: 402px !important;
}
div[class*="st-key-gc_card_pz"] div[data-testid="stVerticalBlock"],
div[class*="st-key-gc_card_formas"] div[data-testid="stVerticalBlock"] {
    justify-content: space-between !important;
}
.gc-card-title {
    font-size: 17px;
    font-weight: 700;
    color: #f8fafc;
    letter-spacing: -0.01em;
    line-height: 1.25;
    margin: 2px 0 6px 0;
}
@media (max-width: 820px) {
    div[class*="st-key-gc_card_"] {
        min-height: auto !important;
        padding: 13px 14px 12px 14px !important;
    }
    .gc-card-title {
        font-size: 15.5px;
    }
}
</style>"""

_ORIGEM_LABEL = {
    "of_credit": "Cartão (OF)",
    "of_bank": "Conta/Pix (OF)",
    "manual": "Manual",
    "recorrente": "Fixa/Pix",
}


_MODO_SO_CARTAO = "💳 Só Cartão de Crédito (Fatura)"
_MODO_SO_PIX = "⚡ Só Pix"
_MODO_SO_BOLETO = "📄 Só Boletos"


def _garantir_estado_gastos() -> None:
    if "gastos_transacoes" not in st.session_state:
        st.session_state["gastos_transacoes"] = []
    if "gastos_recorrentes" not in st.session_state:
        st.session_state["gastos_recorrentes"] = []
    if "gastos_metas_cat" not in st.session_state:
        st.session_state["gastos_metas_cat"] = {}
    if "gastos_regras_cat" not in st.session_state:
        st.session_state["gastos_regras_cat"] = {}
    if "gastos_meu_nome_pix" not in st.session_state:
        st.session_state["gastos_meu_nome_pix"] = ""
    if "gastos_pix_ign_proprio" not in st.session_state:
        st.session_state["gastos_pix_ign_proprio"] = True
    if "gastos_pix_ign_cartao" not in st.session_state:
        st.session_state["gastos_pix_ign_cartao"] = True
    if "gastos_cc_dia_virada" not in st.session_state:
        st.session_state["gastos_cc_dia_virada"] = 0
    if "gastos_cc_dia_venc" not in st.session_state:
        st.session_state["gastos_cc_dia_venc"] = 0
    if "gastos_cc_modo_fatura" not in st.session_state:
        st.session_state["gastos_cc_modo_fatura"] = "virada"
    if "gastos_cc_ign_pendentes" not in st.session_state:
        st.session_state["gastos_cc_ign_pendentes"] = False
    if "gastos_categorias_custom" not in st.session_state:
        st.session_state["gastos_categorias_custom"] = []
    if "gastos_faturas_of" not in st.session_state:
        st.session_state["gastos_faturas_of"] = []


def _card_kpi(titulo: str, valor: str, sub: str, cor_borda: str, cor_txt: str) -> str:
    return (
        f"<div style='background:linear-gradient(145deg, rgba(15,23,42,0.92), rgba(10,16,30,0.98));"
        f"border:1px solid {cor_borda};border-radius:12px;padding:13px 15px;'>"
        f"<div style='font-size:12px;color:{cor_txt};font-weight:600;'>{titulo}</div>"
        f"<div style='font-size:21px;font-weight:800;color:#f8fafc;margin:4px 0;white-space:nowrap;'>{valor}</div>"
        f"<div style='font-size:11.5px;color:#94a3b8;'>{sub}</div></div>"
    )


def _filtrar_df(
    transacoes: list[dict],
    periodo: str,
    mes_sel: str,
    origem_f: str,
    cats_f: list[str],
    incluir_ign: bool,
    fatura_sel: str = "",
    cartao_sel: str = "Todos",
    pix_ign_proprio: bool = True,
    pix_ign_cartao: bool = True,
    meu_nome_cpf: str = "",
    retornar_stats: bool = False,
    dia_virada: int = 0,
    dia_venc: int = 0,
    modo_fatura: str = "virada",
    ign_pendentes: bool = False,
    faturas_fechadas: set[str] | None = None,
    usar_ciclo_cc: bool = False,
):
    stats = {"n_proprio": 0, "val_proprio": 0.0, "n_cartao": 0, "val_cartao": 0.0, "n_pend": 0, "val_pend": 0.0}
    if not transacoes:
        return (pd.DataFrame(), stats) if retornar_stats else pd.DataFrame()
    df = pd.DataFrame(transacoes)
    if df.empty:
        return (df, stats) if retornar_stats else df
    hoje = datetime.now(BRT).date()
    if not incluir_ign:
        df = df[~df["ignorar"].fillna(False).astype(bool)]

    if origem_f == _MODO_SO_CARTAO:
        mask_cc = (df["origem"] == "of_credit") | (df["forma_pagamento"] == "Cartão de Crédito")
        df = df[mask_cc].copy()
        if cartao_sel and cartao_sel != "Todos":
            df = df[df["conta"].fillna("").astype(str) == cartao_sel]
        if not df.empty:
            df["_fatura_k"] = [
                chave_fatura_tx(r, dia_virada=dia_virada, dia_venc=dia_venc, modo=modo_fatura)
                for r in df.to_dict("records")
            ]
            if periodo == "Mês específico" and fatura_sel and fatura_sel != "Todas":
                df = df[df["_fatura_k"] == fatura_sel]
            elif periodo == "Últimos 3 meses":
                ym_cut = (hoje - timedelta(days=90)).strftime("%Y-%m")
                df = df[df["_fatura_k"] >= ym_cut]
            elif periodo == "Últimos 6 meses":
                ym_cut = (hoje - timedelta(days=180)).strftime("%Y-%m")
                df = df[df["_fatura_k"] >= ym_cut]
            elif periodo == "Últimos 12 meses":
                ym_cut = (hoje - timedelta(days=365)).strftime("%Y-%m")
                df = df[df["_fatura_k"] >= ym_cut]
            if "status" in df.columns:
                mask_p = df["status"].fillna("").astype(str).str.upper() == "PENDING"
                stats["n_pend"] = int(mask_p.sum())
                stats["val_pend"] = float(df.loc[mask_p, "valor"].sum()) if stats["n_pend"] > 0 else 0.0
                if ign_pendentes and stats["n_pend"] > 0:
                    # Nunca oculta pendentes de faturas abertas/parciais (sem fechamento oficial em /bills)
                    if faturas_fechadas is not None:
                        mask_fech = df["_fatura_k"].isin(faturas_fechadas)
                        df = df[~(mask_p & mask_fech)]
                    else:
                        df = df[~mask_p]
            df = df.drop(columns=["_fatura_k"], errors="ignore")
    elif origem_f == "Todas":
        recs = df.to_dict("records")
        keep_idx = []
        ym_cut_map = {
            "Últimos 3 meses": (hoje - timedelta(days=90)).strftime("%Y-%m"),
            "Últimos 6 meses": (hoje - timedelta(days=180)).strftime("%Y-%m"),
            "Últimos 12 meses": (hoje - timedelta(days=365)).strftime("%Y-%m"),
        }
        dt_cut_map = {
            "Últimos 3 meses": (hoje - timedelta(days=90)).strftime("%Y-%m-%d"),
            "Últimos 6 meses": (hoje - timedelta(days=180)).strftime("%Y-%m-%d"),
            "Últimos 12 meses": (hoje - timedelta(days=365)).strftime("%Y-%m-%d"),
        }
        ym_cut = ym_cut_map.get(periodo, "")
        dt_cut = dt_cut_map.get(periodo, "")
        for i, r in enumerate(recs):
            eh_cc_r = (r.get("origem") == "of_credit") or (r.get("forma_pagamento") == "Cartão de Crédito")
            eh_pix_r = eh_pix_transacao(r)
            eh_rec_r = (r.get("origem") == "recorrente")
            eh_bol_r = eh_boleto_transacao(r)
            if not (eh_cc_r or eh_pix_r or eh_rec_r or eh_bol_r):
                continue
            val_r = float(r.get("valor") or 0.0)
            if eh_cc_r:
                if cartao_sel and cartao_sel != "Todos" and str(r.get("conta") or "") != cartao_sel:
                    continue
                fk_r = chave_fatura_tx(r, dia_virada=dia_virada, dia_venc=dia_venc, modo=modo_fatura)
                if periodo == "Mês específico" and mes_sel and fk_r != mes_sel:
                    continue
                if ym_cut and fk_r < ym_cut:
                    continue
            else:
                dt_r = str(r.get("data") or "")
                if usar_ciclo_cc and dia_virada > 0:
                    comp_r = calcular_competencia_fatura(dt_r, dia_virada, dia_venc)[0]
                    if periodo == "Mês específico" and mes_sel and comp_r != mes_sel:
                        continue
                    if ym_cut and comp_r < ym_cut:
                        continue
                else:
                    if periodo == "Mês específico" and mes_sel and dt_r[:7] != mes_sel:
                        continue
                    if dt_cut and dt_r < dt_cut:
                        continue
            if eh_pix_r:
                if pix_ign_proprio and eh_pix_proprio_transacao(r, meu_nome_cpf):
                    stats["n_proprio"] += 1
                    stats["val_proprio"] += val_r
                    continue
                if pix_ign_cartao and eh_pix_cartao_transacao(r):
                    stats["n_cartao"] += 1
                    stats["val_cartao"] += val_r
                    continue
            if eh_cc_r:
                st_r = str(r.get("status") or "").upper().strip()
                if st_r == "PENDING":
                    stats["n_pend"] += 1
                    stats["val_pend"] += val_r
                    if ign_pendentes and (faturas_fechadas is None or fk_r in faturas_fechadas):
                        continue
            keep_idx.append(i)
        df = df.iloc[keep_idx].copy()
    else:
        if usar_ciclo_cc and dia_virada > 0 and not df.empty:
            df = df.copy()
            df["_comp_cic"] = [
                calcular_competencia_fatura(str(d or ""), dia_virada, dia_venc)[0]
                for d in df["data"].tolist()
            ]
            if periodo == "Mês específico" and mes_sel:
                df = df[df["_comp_cic"] == mes_sel]
            elif periodo == "Últimos 3 meses":
                ym_cut = (hoje - timedelta(days=90)).strftime("%Y-%m")
                df = df[df["_comp_cic"] >= ym_cut]
            elif periodo == "Últimos 6 meses":
                ym_cut = (hoje - timedelta(days=180)).strftime("%Y-%m")
                df = df[df["_comp_cic"] >= ym_cut]
            elif periodo == "Últimos 12 meses":
                ym_cut = (hoje - timedelta(days=365)).strftime("%Y-%m")
                df = df[df["_comp_cic"] >= ym_cut]
            df = df.drop(columns=["_comp_cic"], errors="ignore")
        else:
            if periodo == "Mês específico" and mes_sel:
                df = df[df["data"].astype(str).str.slice(0, 7) == mes_sel]
            elif periodo == "Últimos 3 meses":
                dt_cut = (hoje - timedelta(days=90)).strftime("%Y-%m-%d")
                df = df[df["data"].astype(str) >= dt_cut]
            elif periodo == "Últimos 6 meses":
                dt_cut = (hoje - timedelta(days=180)).strftime("%Y-%m-%d")
                df = df[df["data"].astype(str) >= dt_cut]
            elif periodo == "Últimos 12 meses":
                dt_cut = (hoje - timedelta(days=365)).strftime("%Y-%m-%d")
                df = df[df["data"].astype(str) >= dt_cut]

        if origem_f == _MODO_SO_PIX:
            recs = df.to_dict("records")
            keep_idx = []
            for i, r in enumerate(recs):
                if not eh_pix_transacao(r):
                    continue
                eh_self = eh_pix_proprio_transacao(r, meu_nome_cpf)
                eh_cc_pix = eh_pix_cartao_transacao(r)
                val_r = float(r.get("valor") or 0.0)
                if pix_ign_proprio and eh_self:
                    stats["n_proprio"] += 1
                    stats["val_proprio"] += val_r
                    continue
                if pix_ign_cartao and eh_cc_pix:
                    stats["n_cartao"] += 1
                    stats["val_cartao"] += val_r
                    continue
                keep_idx.append(i)
            df = df.iloc[keep_idx].copy()
        elif origem_f == _MODO_SO_BOLETO:
            recs = df.to_dict("records")
            keep_idx = [i for i, r in enumerate(recs) if eh_boleto_transacao(r)]
            df = df.iloc[keep_idx].copy()

    if cats_f and not df.empty:
        df = df[df["categoria"].isin(cats_f)]
    df_out = df.copy()
    return (df_out, stats) if retornar_stats else df_out


def _render_sync_of(
    obter_credenciais_fn,
    obter_item_ids_fn,
    obter_apelidos_fn,
    autenticar_fn,
    salvar_fn,
) -> None:
    with st.expander("🔄 **Sincronizar Cartão & Conta via Open Finance (Pluggy)**", expanded=False):
        st.caption(
            "Puxa o extrato detalhado dos seus cartões de crédito conectados no Open Finance (estabelecimento, data, parcela e categoria). "
            "Pagamentos de fatura e estornos são marcados automaticamente como **ignorados** para não duplicar gastos. "
            "Suas **edições manuais nunca são sobrescritas** ao sincronizar novamente."
        )
        c1, c2, c3 = st.columns([1.0, 1.4, 1.1], vertical_alignment="bottom")
        with c1:
            dias = st.selectbox("Buscar últimos:", [30, 60, 90, 180, 365], index=3, format_func=lambda d: f"{d} dias", key="gc_sync_dias")
        with c2:
            inc_bank = st.checkbox(
                "Incluir saídas da conta corrente (Pix / Boleto / Débito)",
                value=False,
                key="gc_sync_bank",
                help="Opcional: ignora pagamentos de fatura e aplicações/resgates de investimento.",
            )
        with c3:
            atualizar_fat = st.checkbox("Atualizar fatura na Carteira", value=True, key="gc_sync_upd_fat")
        if st.button("⚡ Puxar Gastos do Open Finance", type="primary", use_container_width=True, key="gc_btn_sync"):
            cid, csec = obter_credenciais_fn()
            i_ids = obter_item_ids_fn()
            if not cid or not csec or not i_ids:
                st.warning("Conecte seus bancos primeiro na aba **Minha Carteira → 🔄 Sincronizar (Open Finance)**.")
            else:
                with st.spinner("Buscando transações detalhadas no Open Finance..."):
                    ak, err_ak = autenticar_fn(cid, csec)
                    if not ak:
                        st.error(f"Erro ao autenticar no Pluggy: {err_ak or 'credenciais inválidas'}")
                    else:
                        regras = st.session_state.get("gastos_regras_cat") or {}
                        apelidos = obter_apelidos_fn() if callable(obter_apelidos_fn) else {}
                        res = buscar_transacoes_cartao_pluggy(
                            ak, i_ids, dias_atras=int(dias), incluir_bank_saidas=bool(inc_bank),
                            apelidos_por_item=apelidos, regras_custom=regras,
                            meu_nome_cpf=str(st.session_state.get("gastos_meu_nome_pix") or ""),
                        )
                        tit_of = str(res.get("titular_nome") or "").strip()
                        if tit_of and not str(st.session_state.get("gastos_meu_nome_pix") or "").strip():
                            st.session_state["gastos_meu_nome_pix"] = tit_of
                        fats_of = res.get("faturas_of") or []
                        if fats_of:
                            st.session_state["gastos_faturas_of"] = fats_of
                            # Prefere automaticamente o agrupamento oficial do Open Finance quando /bills existe
                            st.session_state["gastos_cc_modo_fatura"] = "auto"
                            st.session_state.pop("gc_cc_modo_sel", None)
                            # Auto-preenche dia de fechamento e vencimento se ainda não configurados
                            fats_ord = sorted(fats_of, key=lambda b: str(b.get("fatura_venc") or ""), reverse=True)
                            if int(st.session_state.get("gastos_cc_dia_virada") or 0) == 0:
                                for b in fats_ord:
                                    cf = str(b.get("fatura_fech") or "")
                                    if len(cf) == 10:
                                        st.session_state["gastos_cc_dia_virada"] = int(cf[8:10])
                                        break
                            if int(st.session_state.get("gastos_cc_dia_venc") or 0) == 0:
                                for b in fats_ord:
                                    vf = str(b.get("fatura_venc") or "")
                                    if len(vf) == 10:
                                        st.session_state["gastos_cc_dia_venc"] = int(vf[8:10])
                                        break
                        atuais = st.session_state.get("gastos_transacoes") or []
                        cats_extra_sync = st.session_state.get("gastos_categorias_custom") or []
                        mescladas, n_add, n_upd = mesclar_transacoes_of(
                            atuais, res["transacoes"], regras_custom=regras, cats_extra=cats_extra_sync,
                        )
                        st.session_state["gastos_transacoes"] = mescladas
                        saldos_cc = {
                            str(c["nome"]): round(float(c.get("balance") or 0.0), 2)
                            for c in (res.get("contas") or [])
                            if c.get("tipo") == "CREDIT"
                        }
                        if saldos_cc:
                            st.session_state["gastos_saldos_cc_of"] = saldos_cc
                        if atualizar_fat and float(res.get("total_faturas") or 0.0) > 0.0:
                            st.session_state["cart_valor_cartao"] = float(res["total_faturas"])
                            st.session_state["_sync_input_cc_of"] = float(res["total_faturas"])
                        extra_of = " Modo ajustado para **Open Finance (/bills)**." if fats_of else ""
                        st.session_state["_gc_sync_msg"] = (
                            f"Sincronização concluída: **{n_add}** nova(s) transação(ões), **{n_upd}** atualizada(s), "
                            f"**{len(res['contas'])}** conta(s) lida(s), **{len(fats_of)}** fatura(s) oficial(is).{extra_of}"
                        )
                        st.session_state["_gc_sync_contas"] = res["contas"]
                        st.session_state["_gc_sync_erros"] = res["erros"]
                        salvar_fn()
                        st.rerun()
        msg = st.session_state.pop("_gc_sync_msg", None)
        if msg:
            st.success(msg)
        contas_fb = st.session_state.get("_gc_sync_contas") or []
        if contas_fb:
            resumo_c = " · ".join(
                f"**{c['nome']}** ({c['qtd_tx']} tx" + (f", fatura R$ {fmt_brl(c['balance'])})" if c["tipo"] == "CREDIT" and c["balance"] > 0 else ")")
                for c in contas_fb
            )
            st.caption(f"Contas lidas no último sync: {resumo_c}")
        for err_s in (st.session_state.pop("_gc_sync_erros", None) or [])[:5]:
            st.caption(f"⚠️ {err_s}")


def _df_liquido_para_graficos(df_in: pd.DataFrame) -> pd.DataFrame:
    """Ajusta os valores para refletir o líquido (compras - estornos/descontos) mantendo soma exata sem negativos."""
    if df_in.empty or "sinal" not in df_in.columns:
        return df_in
    sinais = pd.to_numeric(df_in["sinal"], errors="coerce").fillna(1)
    if not (sinais < 0).any():
        return df_in
    df_pos = df_in[sinais >= 0].copy()
    df_neg = df_in[sinais < 0].copy()
    if df_pos.empty:
        return df_pos
    tot_pos = float(df_pos["valor"].sum())
    tot_neg = float(df_neg["valor"].sum())
    tot_liq = round(tot_pos - tot_neg, 2)
    if tot_liq <= 0.0:
        return df_pos.iloc[0:0].copy()

    # Abate primeiro dentro de cada categoria; excedentes negativos são rateados proporcionalmente
    pos_cat = df_pos.groupby("categoria")["valor"].sum().to_dict()
    neg_cat = df_neg.groupby("categoria")["valor"].sum().to_dict()
    liq_cat: dict[str, float] = {}
    excedente = 0.0
    for c, vp in pos_cat.items():
        vn = float(neg_cat.get(c, 0.0))
        rest = vp - vn
        if rest > 0.0:
            liq_cat[c] = rest
        else:
            liq_cat[c] = 0.0
            excedente += abs(rest)
    for c, vn in neg_cat.items():
        if c not in pos_cat:
            excedente += float(vn)
    if excedente > 0.0:
        soma_rest = sum(liq_cat.values())
        if soma_rest > 0.0:
            fator_exc = max(0.0, (soma_rest - excedente) / soma_rest)
            liq_cat = {c: v * fator_exc for c, v in liq_cat.items()}

    def _fator_cat(cat_nm: str) -> float:
        vp = float(pos_cat.get(cat_nm, 0.0))
        if vp <= 0.0:
            return 0.0
        return max(0.0, float(liq_cat.get(cat_nm, 0.0)) / vp)

    fatores = df_pos["categoria"].map(_fator_cat)
    df_pos["valor"] = (df_pos["valor"].astype(float) * fatores).round(4)
    df_pos = df_pos[df_pos["valor"] > 0.0001].copy()
    return df_pos


def _render_subtab_graficos(
    df: pd.DataFrame,
    df_periodo_base: pd.DataFrame,
    metas_cat: dict[str, float],
    coluna_tempo: str = "data",
    dia_virada: int = 0,
    dia_venc: int = 0,
    modo_fatura: str = "virada",
) -> None:
    df = _df_liquido_para_graficos(df)
    if not df_periodo_base.empty and "sinal" in df_periodo_base.columns:
        sinais_b = pd.to_numeric(df_periodo_base["sinal"], errors="coerce").fillna(1)
        if (sinais_b < 0).any():
            tmp_b = df_periodo_base.copy()
            if coluna_tempo == "fatura":
                tmp_b["_grp_t"] = [
                    chave_fatura_tx(r, dia_virada=dia_virada, dia_venc=dia_venc, modo=modo_fatura)
                    for r in tmp_b.to_dict("records")
                ]
            else:
                tmp_b["_grp_t"] = tmp_b["data"].astype(str).str.slice(0, 7)
            partes_b = [_df_liquido_para_graficos(sub) for _, sub in tmp_b.groupby("_grp_t", sort=False)]
            df_periodo_base = pd.concat(partes_b, ignore_index=True).drop(columns=["_grp_t"], errors="ignore") if partes_b else tmp_b.iloc[0:0]
    if df.empty:
        st.info("Sem gastos neste filtro. Sincronize seu cartão via Open Finance ou adicione uma despesa manual/Pix na aba **➕ Adicionar & Pix Fixos**.")
        return

    st.markdown(_GC_GRAFICOS_CSS, unsafe_allow_html=True)
    cats_custom = st.session_state.get("gastos_categorias_custom") or []
    cores_map = mapa_cores_categorias(cats_custom)

    grp_cat = df.groupby("categoria", as_index=False)["valor"].sum().sort_values("valor", ascending=False)
    labels_cat = grp_cat["categoria"].tolist()
    vals_cat = grp_cat["valor"].tolist()
    cores_cat = [cores_map.get(c, "#9fb3c8") for c in labels_cat]

    grp_fp = df.groupby("forma_pagamento", as_index=False)["valor"].sum().sort_values("valor", ascending=False)
    labels_fp = grp_fp["forma_pagamento"].tolist()
    vals_fp = grp_fp["valor"].tolist()
    cores_fp = [_CORES_FORMAS.get(f, "#9fb3c8") for f in labels_fp]

    g1, g2 = st.columns([1.0, 1.0], gap="medium")
    with g1:
        with st.container(key="gc_card_pz"):
            modo_pz = st.radio("Formato:", ["Rosca", "Pizza"], horizontal=True, key="gc_modo_pizza", label_visibility="collapsed")
            st.markdown("<div class='gc-card-title'>Distribuição por Categoria (%)</div>", unsafe_allow_html=True)
            st.plotly_chart(
                criar_fig_categorias_pizza(df, modo=modo_pz.lower(), mostrar_titulo=False, mostrar_legenda=False, altura=276, cores_extra=cores_map),
                use_container_width=True, key="gc_fig_pz", config=_GC_PLOT_CFG,
            )
            st.markdown(
                html_legenda_resumo_donut(labels_cat, vals_cat, cores_cat, max_com_pct=2, max_itens=5),
                unsafe_allow_html=True,
            )
    with g2:
        with st.container(key="gc_card_bar_cat"):
            st.markdown("<div class='gc-card-title'>Ranking de Categorias (R$ e %)</div>", unsafe_allow_html=True)
            st.plotly_chart(
                criar_fig_categorias_barras(df, mostrar_titulo=False, altura_min=340, cores_extra=cores_map),
                use_container_width=True, key="gc_fig_bar_cat", config=_GC_PLOT_CFG,
            )

    g3, g4 = st.columns([1.0, 1.0], gap="medium")
    with g3:
        with st.container(key="gc_card_ev"):
            ag_ev = st.radio("Empilhar por:", ["Categoria", "Forma de Pagamento"], horizontal=True, key="gc_ev_agr", label_visibility="collapsed")
            if coluna_tempo == "fatura":
                titulo_ev = "Evolução por Fatura" if ag_ev == "Categoria" else "Evolução por Fatura: Forma de Pagamento"
            else:
                titulo_ev = "Evolução Mensal por Categoria" if ag_ev == "Categoria" else "Evolução Mensal: Cartão vs Pix / Outros"
            st.markdown(f"<div class='gc-card-title'>{titulo_ev}</div>", unsafe_allow_html=True)
            base_ev = df_periodo_base if not df_periodo_base.empty else df
            st.plotly_chart(
                criar_fig_evolucao_mensal(
                    base_ev,
                    agrupar_por="categoria" if ag_ev == "Categoria" else "forma",
                    mostrar_titulo=False,
                    altura=312,
                    coluna_tempo=coluna_tempo,
                    dia_virada=dia_virada,
                    dia_venc=dia_venc,
                    modo_fatura=modo_fatura,
                    cores_extra=cores_map,
                ),
                use_container_width=True, key="gc_fig_ev", config=_GC_PLOT_CFG,
            )
    with g4:
        with st.container(key="gc_card_formas"):
            st.markdown("<div class='gc-card-title'>Cartão vs Pix / Outras Formas</div>", unsafe_allow_html=True)
            st.plotly_chart(
                criar_fig_formas_pagamento(df, mostrar_titulo=False, mostrar_legenda=False, altura=282),
                use_container_width=True, key="gc_fig_formas", config=_GC_PLOT_CFG,
            )
            st.markdown(
                html_legenda_resumo_donut(labels_fp, vals_fp, cores_fp, max_com_pct=3, max_itens=6, mostrar_todos_pct=True),
                unsafe_allow_html=True,
            )

    g5, g6 = st.columns([1.0, 1.0], gap="medium")
    with g5:
        with st.container(key="gc_card_dia"):
            modo_dia = st.radio("Visão diária:", ["Dia do mês", "Dia da semana"], horizontal=True, key="gc_modo_dia", label_visibility="collapsed")
            titulo_dia = "Gastos por Dia do Mês" if modo_dia == "Dia do mês" else "Gastos por Dia da Semana"
            st.markdown(f"<div class='gc-card-title'>{titulo_dia}</div>", unsafe_allow_html=True)
            st.plotly_chart(
                criar_fig_por_dia(df, modo="dia_mes" if modo_dia == "Dia do mês" else "dia_semana", mostrar_titulo=False, altura=306),
                use_container_width=True, key="gc_fig_dia", config=_GC_PLOT_CFG,
            )
    with g6:
        with st.container(key="gc_card_top_est"):
            n_est = min(12, int(df["descricao"].nunique()))
            st.markdown(f"<div class='gc-card-title'>Top {n_est} Estabelecimentos / Despesas</div>", unsafe_allow_html=True)
            st.plotly_chart(
                criar_fig_top_estabelecimentos(df, top_n=12, mostrar_titulo=False, altura_min=332),
                use_container_width=True, key="gc_fig_top_est", config=_GC_PLOT_CFG,
            )

    with st.container(key="gc_card_tree"):
        st.markdown("<div class='gc-card-title'>Mapa de Gastos (Categoria → Estabelecimento)</div>", unsafe_allow_html=True)
        st.plotly_chart(
            criar_fig_treemap(df, mostrar_titulo=False, altura=310, cores_extra=cores_map),
            use_container_width=True, key="gc_fig_tree", config=_GC_PLOT_CFG,
        )

    if any(float(v or 0.0) > 0.0 for v in metas_cat.values()):
        gastos_cat = df.groupby("categoria")["valor"].sum().to_dict()
        with st.container(key="gc_card_orc"):
            st.markdown("<div class='gc-card-title'>Orçamento Mensal: Gasto Real vs Meta</div>", unsafe_allow_html=True)
            st.plotly_chart(
                criar_fig_orcamento(gastos_cat, metas_cat, mostrar_titulo=False, cats_extra=cats_custom),
                use_container_width=True, key="gc_fig_orc_g", config=_GC_PLOT_CFG,
            )


def _render_subtab_adicionar(mes_ref: str, salvar_fn) -> None:
    cats_custom = normalizar_categorias_custom(st.session_state.get("gastos_categorias_custom") or [])
    cats_todas = todas_categorias(cats_custom)
    icones_map = mapa_icones_categorias(cats_custom)
    st.markdown("##### ➕ Registrar Despesa Manual (Pix, Débito, Boleto, Dinheiro ou Cartão)")
    with st.form("gc_form_add_manual", clear_on_submit=True):
        c1, c2, c3 = st.columns([0.9, 1.8, 0.9])
        with c1:
            dt_in = st.date_input("Data:", value=datetime.now(BRT).date(), format="DD/MM/YYYY", key="gc_add_dt")
        with c2:
            desc_in = st.text_input("Descrição / Estabelecimento:", placeholder="Ex: Aluguel, Mercado, Pix Internet...", key="gc_add_desc")
        with c3:
            val_in = st.number_input("Valor (R$):", min_value=0.01, step=10.0, format="%.2f", key="gc_add_val")
        c4, c5, c6 = st.columns([1.2, 1.1, 1.1])
        with c4:
            cat_in = st.selectbox("Categoria:", cats_todas, format_func=lambda c: f"{icones_map.get(c, '🏷️')} {c}", key="gc_add_cat")
        with c5:
            forma_in = st.selectbox("Forma de Pagamento:", FORMAS_PAGAMENTO, index=1, key="gc_add_forma")
        with c6:
            conta_in = st.text_input("Banco / Conta (opcional):", placeholder="Ex: Nubank, Itaú", key="gc_add_conta")
        c7, c8 = st.columns([1.8, 1.2], vertical_alignment="center")
        with c7:
            obs_in = st.text_input("Observação (opcional):", key="gc_add_obs")
        with c8:
            salvar_fixa = st.checkbox("Salvar também como fixa mensal (Pix automático)", value=False, key="gc_add_fixa")
        if st.form_submit_button("💾 Adicionar Despesa", type="primary", use_container_width=True):
            if not str(desc_in).strip():
                st.warning("Informe a descrição da despesa.")
            else:
                tx_id = "man_" + hashlib.md5(f"{dt_in}|{desc_in}|{val_in}|{datetime.now().timestamp()}".encode()).hexdigest()[:12]
                tx = normalizar_transacao({
                    "id": tx_id, "data": dt_in.strftime("%Y-%m-%d"), "descricao": desc_in.strip(),
                    "valor": float(val_in), "categoria": cat_in, "forma_pagamento": forma_in,
                    "conta": conta_in.strip() or "Manual", "origem": "manual", "obs": obs_in.strip(),
                }, cats_extra=cats_custom)
                if tx:
                    lista = list(st.session_state.get("gastos_transacoes") or [])
                    lista.append(tx)
                    st.session_state["gastos_transacoes"] = normalizar_lista_transacoes(lista, cats_extra=cats_custom)
                if salvar_fixa:
                    rec = normalizar_recorrente({
                        "descricao": desc_in.strip(), "valor": float(val_in), "categoria": cat_in,
                        "forma_pagamento": forma_in, "dia_venc": min(28, int(dt_in.day)),
                        "conta": conta_in.strip() or "Fixa Mensal", "ativa": True,
                    }, cats_extra=cats_custom)
                    if rec:
                        recs = list(st.session_state.get("gastos_recorrentes") or [])
                        recs.append(rec)
                        st.session_state["gastos_recorrentes"] = normalizar_lista_recorrentes(recs, cats_extra=cats_custom)
                salvar_fn()
                st.success(f"Despesa **{desc_in.strip()}** (R$ {fmt_brl(val_in)}) adicionada!")
                st.rerun()

    st.markdown("---")
    st.markdown("##### 🔁 Despesas Fixas / Recorrentes (Pix automático, Aluguel, Internet...)")
    recs = normalizar_lista_recorrentes(st.session_state.get("gastos_recorrentes") or [], cats_extra=cats_custom)
    c_r1, c_r2 = st.columns([2.2, 1.0], vertical_alignment="center")
    with c_r1:
        st.caption(f"Cadastre contas que você paga todo mês fora do cartão. Você pode lançá-las no mês **{mes_ref[5:7]}/{mes_ref[:4]}** com 1 clique.")
    with c_r2:
        if st.button(f"⚡ Lançar fixas em {mes_ref[5:7]}/{mes_ref[:4]}", disabled=not recs, use_container_width=True, key="gc_btn_lancar_rec"):
            novas, n_add = aplicar_recorrentes_no_mes(st.session_state.get("gastos_transacoes") or [], recs, mes_ref, cats_extra=cats_custom)
            st.session_state["gastos_transacoes"] = novas
            salvar_fn()
            if n_add:
                st.success(f"{n_add} despesa(s) fixa(s) lançada(s) em {mes_ref[5:7]}/{mes_ref[:4]}!")
            else:
                st.info(f"Todas as despesas fixas ativas já estavam lançadas em {mes_ref[5:7]}/{mes_ref[:4]}.")
            st.rerun()

    if recs:
        for i, r in enumerate(recs):
            rc1, rc2, rc3, rc4, rc5 = st.columns([2.2, 1.0, 1.1, 0.7, 0.4], vertical_alignment="center")
            rc1.markdown(f"**{r['descricao']}** · _{r['forma_pagamento']}_ · dia {r['dia_venc']:02d}")
            rc2.markdown(f"{icones_map.get(r['categoria'], '🏷️')} {r['categoria']}")
            rc3.markdown(f"**R$ {fmt_brl(r['valor'])}**")
            ativa = rc4.toggle("Ativa", value=bool(r.get("ativa", True)), key=f"gc_rec_at_{r['id']}_{i}")
            if ativa != bool(r.get("ativa", True)):
                recs[i]["ativa"] = ativa
                st.session_state["gastos_recorrentes"] = normalizar_lista_recorrentes(recs, cats_extra=cats_custom)
                salvar_fn()
                st.rerun()
            if rc5.button("🗑️", key=f"gc_rec_del_{r['id']}_{i}", help="Excluir despesa fixa"):
                st.session_state["gastos_recorrentes"] = [x for x in recs if x["id"] != r["id"]]
                salvar_fn()
                st.rerun()
    else:
        st.info("Nenhuma despesa fixa cadastrada ainda. Use o formulário acima marcando **Salvar também como fixa mensal**.")


_PALETA_CORES_CUSTOM = (
    "#ff6b9d", "#a3e635", "#f59e0b", "#60a5fa", "#c084fc", "#2dd4bf",
    "#fb7185", "#34d399", "#fbbf24", "#818cf8", "#e879f9", "#38e8ff",
    "#ff8a4c", "#4ade80", "#f43f5e", "#93c5fd", "#fde047", "#f9a8d4",
)


def _hex_rgb(hex_c: str) -> tuple[int, int, int]:
    h = str(hex_c or "").strip().lstrip("#")
    if len(h) != 6:
        return (128, 128, 128)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (128, 128, 128)


def _proxima_cor_livre_cat(cats_custom: list[dict]) -> str:
    usadas = {str(v).lower() for v in CORES_CATEGORIAS.values()} | {
        str(c.get("cor") or "").lower() for c in cats_custom if c.get("cor")
    }
    livres = [cor for cor in _PALETA_CORES_CUSTOM if cor.lower() not in usadas]
    cands = livres or list(_PALETA_CORES_CUSTOM)
    if not usadas:
        return cands[0]
    usadas_rgb = [_hex_rgb(u) for u in usadas]
    # Prefere a primeira cor livre com boa distância visual das já existentes
    melhor_cor = cands[0]
    melhor_dist = -1.0
    for cor in cands:
        r1, g1, b1 = _hex_rgb(cor)
        d_min = min(((r1 - r2) ** 2 + (g1 - g2) ** 2 + (b1 - b2) ** 2) ** 0.5 for r2, g2, b2 in usadas_rgb)
        if d_min >= 85.0:
            return cor
        if d_min > melhor_dist:
            melhor_dist = d_min
            melhor_cor = cor
    return melhor_cor


def _migrar_categoria_estado(nm_ant: str, nm_novo: str, cats_custom_atual: list[dict]) -> None:
    """Atualiza referências de categoria em transações, recorrentes, regras e metas (para renomear ou excluir)."""
    txs_upd = []
    for t in (st.session_state.get("gastos_transacoes") or []):
        t_c = dict(t)
        if t_c.get("categoria") == nm_ant:
            t_c["categoria"] = nm_novo
        txs_upd.append(t_c)
    st.session_state["gastos_transacoes"] = normalizar_lista_transacoes(txs_upd, cats_extra=cats_custom_atual)

    recs_upd = []
    for r_it in (st.session_state.get("gastos_recorrentes") or []):
        r_c = dict(r_it)
        if r_c.get("categoria") == nm_ant:
            r_c["categoria"] = nm_novo
        recs_upd.append(r_c)
    st.session_state["gastos_recorrentes"] = normalizar_lista_recorrentes(recs_upd, cats_extra=cats_custom_atual)

    reg_cur = dict(st.session_state.get("gastos_regras_cat") or {})
    if nm_novo == "Outros":
        reg_upd = {k: v for k, v in reg_cur.items() if v != nm_ant}
    else:
        reg_upd = {k: (nm_novo if v == nm_ant else v) for k, v in reg_cur.items()}
    st.session_state["gastos_regras_cat"] = reg_upd

    metas_cur = dict(st.session_state.get("gastos_metas_cat") or {})
    if nm_ant in metas_cur:
        val_m = metas_cur.pop(nm_ant)
        if nm_novo != "Outros" and nm_novo not in metas_cur:
            metas_cur[nm_novo] = val_m
        st.session_state["gastos_metas_cat"] = metas_cur


def _render_subtab_editar(
    df_view: pd.DataFrame,
    salvar_fn,
    dia_virada: int = 0,
    dia_venc: int = 0,
    modo_fatura: str = "virada",
) -> None:
    cats_custom = normalizar_categorias_custom(st.session_state.get("gastos_categorias_custom") or [])
    cats_todas = todas_categorias(cats_custom)
    nonce = int(st.session_state.get("_gc_ed_nonce", 0))
    cor_sugerida = _proxima_cor_livre_cat(cats_custom)

    with st.expander(f"🏷️ **Criar / Gerenciar Categorias Personalizadas** ({len(cats_custom)})", expanded=False):
        with st.form("gc_form_nova_cat", clear_on_submit=True):
            nc1, nc2, nc3, nc4 = st.columns([1.8, 0.65, 0.55, 1.0], vertical_alignment="bottom")
            with nc1:
                nm_nova = st.text_input("Nova categoria:", placeholder="Ex: Pets, Investimentos, Carro, Namorada...", key="gc_cat_nova_nm")
            with nc2:
                ic_novo = st.text_input("Ícone:", value="🏷️", max_chars=4, key="gc_cat_nova_ic")
            with nc3:
                cor_nova = st.color_picker("Cor (auto):", value=cor_sugerida, key=f"gc_cat_nova_cor_{len(cats_custom)}_{nonce}")
            with nc4:
                btn_criar_cat = st.form_submit_button("➕ Criar categoria", type="primary", use_container_width=True)
            if btn_criar_cat:
                nm_clean = str(nm_nova or "").strip()[:40]
                if not nm_clean:
                    st.warning("Informe um nome para a categoria.")
                elif nm_clean.lower() in {c.lower() for c in cats_todas}:
                    st.warning(f"A categoria **{nm_clean}** já existe.")
                else:
                    nova_lista = cats_custom + [{"nome": nm_clean, "cor": cor_nova, "icone": str(ic_novo or "🏷️").strip()[:4] or "🏷️"}]
                    st.session_state["gastos_categorias_custom"] = normalizar_categorias_custom(nova_lista)
                    st.session_state["_gc_ed_nonce"] = nonce + 1
                    salvar_fn()
                    st.success(f"Categoria **{nm_clean}** criada! Já disponível na tabela, filtros, metas e gráficos.")
                    st.rerun()

        if cats_custom:
            st.caption("Edite nome, ícone ou cor abaixo e clique em **💾** para atualizar (excluir **🗑️** move os lançamentos para **Outros**):")
            for i_c, cc in enumerate(cats_custom):
                h_c = hashlib.md5(cc["nome"].encode("utf-8")).hexdigest()[:8]
                k_suf = f"{h_c}_{i_c}_{nonce}"
                cc0, cc1, cc2, cc3, cc4, cc5 = st.columns([0.18, 1.75, 0.55, 0.45, 0.35, 0.35], vertical_alignment="center")
                cc0.markdown(
                    f"<div style='display:flex;justify-content:center;'>"
                    f"<span style='display:inline-block;width:14px;height:14px;border-radius:50%;background:{cc['cor']};"
                    f"border:1px solid rgba(255,255,255,0.25);'></span></div>",
                    unsafe_allow_html=True,
                )
                nm_ed = cc1.text_input("Nome", value=cc["nome"], max_chars=40, label_visibility="collapsed", key=f"gc_cat_ed_nm_{k_suf}")
                ic_ed = cc2.text_input("Ícone", value=cc["icone"], max_chars=4, label_visibility="collapsed", key=f"gc_cat_ed_ic_{k_suf}")
                cor_ed = cc3.color_picker("Cor", value=cc["cor"], label_visibility="collapsed", key=f"gc_cat_ed_cor_{k_suf}")
                if cc4.button("💾", key=f"gc_cat_upd_{k_suf}", help="Salvar alterações desta categoria"):
                    nm_clean = str(nm_ed or "").strip()[:40]
                    ic_clean = str(ic_ed or "🏷️").strip()[:4] or "🏷️"
                    outras_low = {c.lower() for c in cats_todas if c != cc["nome"]}
                    if not nm_clean:
                        st.warning("O nome da categoria não pode ficar vazio.")
                    elif nm_clean.lower() in outras_low:
                        st.warning(f"Já existe outra categoria chamada **{nm_clean}**.")
                    else:
                        nova_lista = [dict(x) for x in cats_custom]
                        nova_lista[i_c] = {"nome": nm_clean, "cor": cor_ed, "icone": ic_clean}
                        nova_norm = normalizar_categorias_custom(nova_lista)
                        st.session_state["gastos_categorias_custom"] = nova_norm
                        if nm_clean != cc["nome"]:
                            _migrar_categoria_estado(cc["nome"], nm_clean, nova_norm)
                        st.session_state["_gc_ed_nonce"] = nonce + 1
                        salvar_fn()
                        st.toast(f"Categoria '{nm_clean}' atualizada!")
                        st.rerun()
                if cc5.button("🗑️", key=f"gc_cat_del_{k_suf}", help="Excluir categoria"):
                    nm_del = cc["nome"]
                    nova_cats = [x for x in cats_custom if x["nome"] != nm_del]
                    st.session_state["gastos_categorias_custom"] = nova_cats
                    _migrar_categoria_estado(nm_del, "Outros", nova_cats)
                    st.session_state["_gc_ed_nonce"] = nonce + 1
                    salvar_fn()
                    st.rerun()

    if df_view.empty:
        st.info("Nenhum lançamento no filtro atual para editar.")
        return
    st.caption(
        "Edite **Descrição, Valor, Categoria, Forma de Pagamento, Data** ou marque **Ignorar** / **Excluir**. "
        "Lançamentos vindos do Open Finance preservam suas edições nos próximos syncs."
    )
    mapa_grupos: dict[str, list[str]] = {}
    desc_view_map: dict[str, str] = {}
    val_view_map: dict[str, float] = {}
    data_view_map: dict[str, str] = {}
    cat_view_map: dict[str, str] = {}
    forma_view_map: dict[str, str] = {}
    conta_view_map: dict[str, str] = {}
    ign_view_map: dict[str, bool] = {}
    for _r_v in df_view.to_dict("records"):
        _tid_v = str(_r_v.get("id") or "")
        _grp_ids = _r_v.get("_ids_grupo")
        mapa_grupos[_tid_v] = [str(x) for x in _grp_ids] if isinstance(_grp_ids, list) and _grp_ids else [_tid_v]
        desc_view_map[_tid_v] = str(_r_v.get("descricao") or "")
        val_view_map[_tid_v] = float(_r_v.get("valor") or 0.0)
        data_view_map[_tid_v] = str(_r_v.get("data") or "")
        cat_view_map[_tid_v] = str(_r_v.get("categoria") or "Outros")
        forma_view_map[_tid_v] = str(_r_v.get("forma_pagamento") or "Cartão de Crédito")
        conta_view_map[_tid_v] = str(_r_v.get("conta") or "")
        ign_view_map[_tid_v] = bool(_r_v.get("ignorar"))

    df_ed = df_view.copy()
    df_ed["data_dt"] = pd.to_datetime(df_ed["data"], errors="coerce").dt.date
    df_ed["origem_lbl"] = df_ed["origem"].map(lambda o: _ORIGEM_LABEL.get(o, o))
    df_ed["excluir"] = False
    if "parcela" not in df_ed.columns:
        df_ed["parcela"] = ""
    else:
        df_ed["parcela"] = df_ed["parcela"].fillna("").astype(str).replace({"None": "", "nan": ""})
    df_ed["fatura_lbl"] = [
        (lambda k: f"{k[5:7]}/{k[:4]}" if len(k) >= 7 else k)(
            chave_fatura_tx(r, dia_virada=dia_virada, dia_venc=dia_venc, modo=modo_fatura)
        )
        if (r.get("origem") == "of_credit" or r.get("forma_pagamento") == "Cartão de Crédito")
        else "—"
        for r in df_ed.to_dict("records")
    ]
    def _fmt_status_row(r: dict) -> str:
        st_s = str(r.get("status") or "").upper().strip()
        if st_s in ("NAN", "NONE"):
            st_s = ""
        base_s = "Pendente" if st_s == "PENDING" else "Confirmado"
        eh_cc_r = (r.get("origem") == "of_credit") or (r.get("forma_pagamento") == "Cartão de Crédito")
        if not eh_cc_r:
            return base_s
        fo = str(r.get("fatura_orig") or "").lower().strip()
        if fo == "bill":
            return f"{base_s} · Fatura OF"
        if fo == "forecast":
            return f"{base_s} · Prev. OF"
        return f"{base_s} · Virada"

    df_ed["status_lbl"] = [_fmt_status_row(r) for r in df_ed.to_dict("records")]
    if "sinal" in df_ed.columns:
        df_ed["tipo_lbl"] = pd.to_numeric(df_ed["sinal"], errors="coerce").fillna(1).map(
            lambda s: "Crédito (−)" if s < 0 else "Compra (+)"
        )
    else:
        df_ed["tipo_lbl"] = "Compra (+)"
    cols_show = ["id", "ignorar", "data_dt", "fatura_lbl", "tipo_lbl", "descricao", "valor", "categoria", "forma_pagamento", "conta", "parcela", "status_lbl", "origem_lbl", "excluir"]
    df_ed = df_ed[cols_show].reset_index(drop=True)
    editado_df = st.data_editor(
        df_ed,
        hide_index=True,
        use_container_width=True,
        num_rows="fixed",
        key=f"gc_editor_{nonce}",
        column_config={
            "id": None,
            "ignorar": st.column_config.CheckboxColumn("Ignorar", width="small", help="Oculta dos totais e gráficos (ex: pagamento fatura)"),
            "data_dt": st.column_config.DateColumn("Data", format="DD/MM/YYYY", width="small"),
            "fatura_lbl": st.column_config.TextColumn("Fatura", disabled=True, width="small"),
            "tipo_lbl": st.column_config.TextColumn("Tipo", disabled=True, width="small", help="Crédito (−) abate o valor da fatura (estorno/desconto)."),
            "descricao": st.column_config.TextColumn("Descrição", width="medium"),
            "valor": st.column_config.NumberColumn("Valor (R$)", format="R$ %.2f", min_value=0.01, step=1.0, width="small"),
            "categoria": st.column_config.SelectboxColumn("Categoria", options=cats_todas, width="medium", required=True),
            "forma_pagamento": st.column_config.SelectboxColumn("Forma", options=FORMAS_PAGAMENTO, width="small", required=True),
            "conta": st.column_config.TextColumn("Conta/Cartão", width="small"),
            "parcela": st.column_config.TextColumn("Parc.", disabled=True, width="small"),
            "status_lbl": st.column_config.TextColumn("Status", disabled=True, width="small"),
            "origem_lbl": st.column_config.TextColumn("Origem", disabled=True, width="small"),
            "excluir": st.column_config.CheckboxColumn("Excluir", width="small"),
        },
    )
    c_ap, c_sv, c_dl = st.columns([1.6, 1.2, 0.9], vertical_alignment="center")
    aprender = c_ap.checkbox("Aprender regra de categoria ao mudar categoria", value=True, key="gc_aprender_regra")
    if c_sv.button("💾 Salvar alterações da tabela", type="primary", use_container_width=True, key="gc_btn_save_ed"):
        mapa = {t["id"]: dict(t) for t in (st.session_state.get("gastos_transacoes") or [])}
        regras = dict(st.session_state.get("gastos_regras_cat") or {})
        n_alt = n_del = 0
        for _, row in editado_df.iterrows():
            tid = str(row["id"])
            ids_alvo = [x for x in mapa_grupos.get(tid, [tid]) if x in mapa]
            if not ids_alvo:
                continue
            if bool(row.get("excluir")):
                for xid in ids_alvo:
                    mapa.pop(xid, None)
                    n_del += 1
                continue
            eh_grupo = len(ids_alvo) > 1
            dt_v = row["data_dt"]
            dt_s = dt_v.strftime("%Y-%m-%d") if isinstance(dt_v, (date, datetime)) else data_view_map.get(tid, mapa[ids_alvo[0]]["data"])
            desc_n = str(row["descricao"] or desc_view_map.get(tid, "")).strip()[:120]
            val_n = round(abs(float(row["valor"] or val_view_map.get(tid, 0.01))), 2)
            cat_n = str(row["categoria"] or cat_view_map.get(tid, "Outros"))
            forma_n = str(row["forma_pagamento"] or forma_view_map.get(tid, "Cartão de Crédito"))
            conta_n = str(row["conta"] or "").strip()[:60]
            ign_n = bool(row["ignorar"])
            mudou_view = (
                dt_s != data_view_map.get(tid, "")
                or desc_n != desc_view_map.get(tid, "")
                or abs(val_n - val_view_map.get(tid, 0.0)) > 0.004
                or cat_n != cat_view_map.get(tid, "")
                or forma_n != forma_view_map.get(tid, "")
                or conta_n != conta_view_map.get(tid, "")
                or ign_n != ign_view_map.get(tid, False)
            )
            if not mudou_view:
                continue
            if aprender and cat_n != cat_view_map.get(tid, ""):
                desc_base_reg = re.sub(r"\s*\(Antecipação\s*·.*\)$", "", desc_n).strip()
                if len(desc_base_reg) >= 4:
                    regras[desc_base_reg[:28].upper()] = cat_n
            if not eh_grupo:
                orig = mapa[ids_alvo[0]]
                orig.update({
                    "data": dt_s, "descricao": desc_n, "valor": val_n, "categoria": cat_n,
                    "forma_pagamento": forma_n, "conta": conta_n, "ignorar": ign_n, "editado": True,
                })
                mapa[ids_alvo[0]] = orig
                n_alt += 1
            else:
                desc_mudou = desc_n != desc_view_map.get(tid, "")
                val_mudou = abs(val_n - val_view_map.get(tid, 0.0)) > 0.01
                soma_ant = sum(float(mapa[xid].get("valor") or 0.0) for xid in ids_alvo) or 1.0
                for xid in ids_alvo:
                    orig = mapa[xid]
                    if dt_s != data_view_map.get(tid, ""):
                        orig["data"] = dt_s
                    if desc_mudou:
                        orig["descricao"] = desc_n
                    if val_mudou:
                        orig["valor"] = round(float(orig.get("valor") or 0.0) * (val_n / soma_ant), 2)
                    orig.update({
                        "categoria": cat_n, "forma_pagamento": forma_n,
                        "conta": conta_n, "ignorar": ign_n, "editado": True,
                    })
                    mapa[xid] = orig
                    n_alt += 1
        st.session_state["gastos_transacoes"] = normalizar_lista_transacoes(list(mapa.values()), cats_extra=cats_custom)
        st.session_state["gastos_regras_cat"] = regras
        st.session_state["_gc_ed_nonce"] = nonce + 1
        salvar_fn()
        st.success(f"Salvo! **{n_alt}** alterado(s) e **{n_del}** excluído(s).")
        st.rerun()
    df_csv = df_view.drop(columns=["_ids_grupo", "_antecipacao_qtd"], errors="ignore")
    csv_bytes = df_csv.to_csv(index=False).encode("utf-8")
    c_dl.download_button("📥 CSV", data=csv_bytes, file_name="gastos_detalhados.csv", mime="text/csv", use_container_width=True)

    regras_cur = st.session_state.get("gastos_regras_cat") or {}
    if regras_cur:
        with st.expander(f"🧠 Regras de categoria aprendidas ({len(regras_cur)})", expanded=False):
            for pad, cat_r in list(regras_cur.items()):
                rc1, rc2, rc3 = st.columns([2.2, 1.4, 0.4], vertical_alignment="center")
                rc1.markdown(f"`{pad}`")
                rc2.markdown(f"→ **{cat_r}**")
                if rc3.button("🗑️", key=f"gc_reg_del_{hashlib.md5(pad.encode()).hexdigest()[:8]}"):
                    regras_cur.pop(pad, None)
                    st.session_state["gastos_regras_cat"] = regras_cur
                    salvar_fn()
                    st.rerun()


def _render_subtab_metas(df: pd.DataFrame, salvar_fn) -> None:
    cats_custom = normalizar_categorias_custom(st.session_state.get("gastos_categorias_custom") or [])
    cats_todas = todas_categorias(cats_custom)
    icones_map = mapa_icones_categorias(cats_custom)
    metas = dict(st.session_state.get("gastos_metas_cat") or {})
    gastos_cat = df.groupby("categoria")["valor"].sum().to_dict() if not df.empty else {}
    st.caption("Defina um limite mensal em R$ por categoria para acompanhar seu orçamento e receber alertas visuais.")
    novas_metas: dict[str, float] = {}
    cols = st.columns(3, gap="medium")
    for i, cat in enumerate(cats_todas):
        with cols[i % 3]:
            val_m = st.number_input(
                f"{icones_map.get(cat, '🏷️')} {cat}",
                min_value=0.0, value=float(metas.get(cat) or 0.0), step=50.0, format="%.2f",
                key=f"gc_meta_{i}",
            )
            if val_m > 0:
                novas_metas[cat] = round(val_m, 2)
                gasto_c = float(gastos_cat.get(cat) or 0.0)
                pct = gasto_c / val_m * 100.0
                st.progress(min(1.0, gasto_c / val_m))
                cor = "#ef4444" if pct > 100 else ("#fbbf24" if pct >= 80 else "#4ade80")
                st.markdown(f"<div style='font-size:11.5px;margin-top:-10px;margin-bottom:8px;color:{cor};'>R$ {fmt_brl(gasto_c)} / R$ {fmt_brl(val_m)} ({fmt_brl(pct, 0)}%)</div>", unsafe_allow_html=True)
    if st.button("💾 Salvar Metas de Orçamento", type="primary", use_container_width=True, key="gc_btn_save_metas"):
        st.session_state["gastos_metas_cat"] = novas_metas
        salvar_fn()
        st.success("Metas de orçamento salvas!")
        st.rerun()
    if any(v > 0 for v in metas.values()):
        st.plotly_chart(criar_fig_orcamento(gastos_cat, metas, cats_extra=cats_custom), use_container_width=True, key="gc_fig_orc_m")


def render_aba_gastos_cartao(
    obter_credenciais_fn,
    obter_item_ids_fn,
    obter_apelidos_fn,
    autenticar_fn,
    salvar_fn,
) -> None:
    _garantir_estado_gastos()
    st.markdown(
        "<div style='display:flex;align-items:center;gap:12px;margin:4px 0 12px 0;'>"
        "<div style='width:42px;height:42px;border-radius:50%;background:rgba(30,41,59,0.95);"
        "border:1px solid rgba(59,130,246,0.35);display:flex;align-items:center;justify-content:center;font-size:20px;'>💳</div>"
        "<div><div style='font-size:21px;font-weight:800;color:#f8fafc;line-height:1.15;'>Gastos & Despesas — Cartão, Pix e Orçamento</div>"
        "<div style='font-size:12.5px;color:#94a3b8;'>Detalhe suas compras do cartão via Open Finance, adicione Pix/despesas fixas e acompanhe tudo em gráficos.</div></div></div>",
        unsafe_allow_html=True,
    )
    _render_sync_of(obter_credenciais_fn, obter_item_ids_fn, obter_apelidos_fn, autenticar_fn, salvar_fn)

    cats_custom = normalizar_categorias_custom(st.session_state.get("gastos_categorias_custom") or [])
    cats_todas = todas_categorias(cats_custom)
    icones_map = mapa_icones_categorias(cats_custom)
    transacoes = normalizar_lista_transacoes(st.session_state.get("gastos_transacoes") or [], cats_extra=cats_custom)
    mes_atual = datetime.now(BRT).strftime("%Y-%m")
    meses_disp = sorted({t["data"][:7] for t in transacoes} | {mes_atual}, reverse=True)

    _opcoes_modo = [
        "Todas",
        _MODO_SO_CARTAO,
        _MODO_SO_PIX,
        _MODO_SO_BOLETO,
    ]
    modo_atual = st.session_state.get("gc_filt_orig", "Todas")
    if modo_atual not in _opcoes_modo:
        st.session_state["gc_filt_orig"] = "Todas"
        modo_atual = "Todas"

    dia_virada = int(st.session_state.get("gastos_cc_dia_virada") or 0)
    dia_venc = int(st.session_state.get("gastos_cc_dia_venc") or 0)
    modo_fatura = str(st.session_state.get("gastos_cc_modo_fatura") or "virada")
    ign_pendentes = bool(st.session_state.get("gastos_cc_ign_pendentes", False))
    faturas_of_lista = list(st.session_state.get("gastos_faturas_of") or [])

    f1, f2, f3, f4, f5 = st.columns([1.35, 1.0, 1.05, 1.25, 0.8], vertical_alignment="bottom")
    with f1:
        origem_f = st.selectbox("Analisar:", _opcoes_modo, key="gc_filt_orig")
    eh_so_cartao = (origem_f == _MODO_SO_CARTAO)
    eh_so_pix = (origem_f == _MODO_SO_PIX)
    eh_so_boleto = (origem_f == _MODO_SO_BOLETO)
    eh_todas = (origem_f == "Todas")
    with f2:
        periodo = st.selectbox(
            "Período:", ["Mês específico", "Últimos 3 meses", "Últimos 6 meses", "Últimos 12 meses", "Todo o período"],
            index=0, key="gc_filt_per",
        )

    # Barra de configuração da fatura (dia de virada / vencimento / pendentes / cartão)
    cartao_sel = "Todos"
    txs_cc_validas = [
        t for t in transacoes
        if (t.get("origem") == "of_credit" or t.get("forma_pagamento") == "Cartão de Crédito")
        and not bool(t.get("ignorar"))
    ]
    cartoes_disp = sorted({str(t.get("conta") or "").strip() for t in txs_cc_validas if str(t.get("conta") or "").strip()})

    if eh_so_cartao or eh_todas:
        st.markdown(
            "<style>"
            "div[class*='st-key-gc_barra_extra_cc']{"
            "background:rgba(15,32,60,0.85);border:1px solid rgba(72,138,218,0.38);"
            "border-radius:12px;padding:10px 14px 8px 14px;margin:2px 0 10px 0;"
            "}"
            "</style>",
            unsafe_allow_html=True,
        )
        with st.container(key="gc_barra_extra_cc"):
            cols_cc = [1.25, 0.72, 0.72, 0.95, 0.55] if len(cartoes_disp) <= 1 else [1.15, 0.65, 0.65, 1.0, 0.9, 0.5]
            c_list = st.columns(cols_cc, vertical_alignment="bottom")
            idx_c = 0
            with c_list[idx_c]:
                op_ag = ["Dia de virada (manual)", "Open Finance (/bills)"]
                idx_ag = 0 if modo_fatura == "virada" else 1
                ag_sel = st.selectbox(
                    "Agrupar faturas por:", op_ag, index=idx_ag, key="gc_cc_modo_sel",
                    help="Use 'Dia de virada' para agrupar exatamente pelo fechamento e vencimento do seu cartão (ex: fecha dia 7, vence dia 14).",
                )
                modo_fatura = "virada" if ag_sel.startswith("Dia de virada") else "auto"
                st.session_state["gastos_cc_modo_fatura"] = modo_fatura
            idx_c += 1
            with c_list[idx_c]:
                dia_virada = int(st.number_input(
                    "Dia virada:", min_value=0, max_value=31, value=dia_virada, step=1,
                    key="gc_inp_cc_virada",
                    help="Dia em que a fatura fecha/vira (0 = desligado). Ex: 7 (compras de 07/11 a 06/12 vão para a fatura 12/2026).",
                ))
                st.session_state["gastos_cc_dia_virada"] = dia_virada
            idx_c += 1
            with c_list[idx_c]:
                dia_venc = int(st.number_input(
                    "Dia venc.:", min_value=0, max_value=31, value=dia_venc, step=1,
                    key="gc_inp_cc_venc",
                    help="Dia de vencimento da fatura (ex: 14). Define se a fatura vence no mesmo mês ou no mês seguinte ao fechamento.",
                ))
                st.session_state["gastos_cc_dia_venc"] = dia_venc
            idx_c += 1
            if len(cartoes_disp) > 1:
                with c_list[idx_c]:
                    cartao_sel = st.selectbox("Cartão:", ["Todos"] + cartoes_disp, key="gc_filt_cartao_nm")
                idx_c += 1
            with c_list[idx_c]:
                ign_pendentes = st.checkbox(
                    "Ocultar pendentes", value=ign_pendentes, key="gc_chk_cc_pend",
                    help="Atenção: a fatura aberta atual (ex: 01/2027) tem lançamentos PENDING no Nubank. Deixe desmarcado para ver a fatura aberta.",
                )
                st.session_state["gastos_cc_ign_pendentes"] = ign_pendentes
            idx_c += 1
            with c_list[idx_c]:
                if st.button("💾 Salvar", use_container_width=True, key="gc_btn_save_cc_cfg"):
                    salvar_fn()
                    st.toast("Configuração da fatura salva!")

    # Recalcula faturas com o dia_virada / dia_venc / modo atual (valor líquido = compras - estornos/créditos)
    tot_por_fatura: dict[str, float] = {}
    venc_por_fatura: dict[str, str] = {}
    oficial_por_fatura: dict[str, float] = {}
    encargos_por_fatura: dict[str, float] = {}
    tem_fatura_real = False
    for b in faturas_of_lista:
        if cartao_sel != "Todos" and str(b.get("conta") or "") != cartao_sel:
            continue
        fk_b = str(b.get("fatura") or "").strip()
        if fk_b:
            oficial_por_fatura[fk_b] = round(oficial_por_fatura.get(fk_b, 0.0) + float(b.get("total") or 0.0), 2)
            encargos_por_fatura[fk_b] = round(encargos_por_fatura.get(fk_b, 0.0) + float(b.get("encargos") or 0.0), 2)
            if b.get("fatura_venc") and fk_b not in venc_por_fatura:
                venc_por_fatura[fk_b] = str(b["fatura_venc"])
    faturas_fechadas = set(oficial_por_fatura.keys())
    for t in txs_cc_validas:
        if cartao_sel != "Todos" and str(t.get("conta") or "").strip() != cartao_sel:
            continue
        if t.get("fatura"):
            tem_fatura_real = True
        fk = chave_fatura_tx(t, dia_virada=dia_virada, dia_venc=dia_venc, modo=modo_fatura)
        # Nunca oculta lançamentos PENDING de faturas abertas/parciais (sem fechamento oficial em /bills)
        if ign_pendentes and fk in faturas_fechadas and str(t.get("status") or "").upper() == "PENDING":
            continue
        if fk:
            tot_por_fatura[fk] = round(tot_por_fatura.get(fk, 0.0) + valor_efetivo_tx(t), 2)
            if modo_fatura == "auto" and t.get("fatura_venc") and fk not in venc_por_fatura:
                venc_por_fatura[fk] = str(t["fatura_venc"])
    hoje_iso = datetime.now(BRT).strftime("%Y-%m-%d")
    fat_atual_calc = calcular_competencia_fatura(hoje_iso, dia_virada, dia_venc)[0] if dia_virada > 0 else mes_atual
    faturas_disp = sorted(set(tot_por_fatura.keys()) | {fat_atual_calc, mes_atual}, reverse=True)

    fatura_sel = ""
    mes_sel = mes_atual
    usar_ciclo_cc = bool(st.session_state.get("gastos_usar_ciclo_cc", False))
    eh_ciclo_ativo = bool(usar_ciclo_cc and dia_virada > 0 and (eh_so_pix or eh_so_boleto or eh_todas))
    if eh_ciclo_ativo:
        ciclos_disp = sorted(
            {calcular_competencia_fatura(t["data"], dia_virada, dia_venc)[0] for t in transacoes}
            | set(tot_por_fatura.keys())
            | {fat_atual_calc, mes_atual},
            reverse=True,
        )
    else:
        ciclos_disp = meses_disp

    with f3:
        if eh_so_cartao:
            def _fmt_fat(fk: str) -> str:
                lbl_m = f"{fk[5:7]}/{fk[:4]}" if len(fk) >= 7 else fk
                eh_parcial = bool(faturas_fechadas) and (fk not in faturas_fechadas)
                suf = " (parcial)" if eh_parcial else ""
                vl = tot_por_fatura.get(fk, 0.0)
                return f"{lbl_m}{suf} · R$ {fmt_brl(vl)}" if vl > 0 else f"{lbl_m}{suf}"

            fatura_sel = st.selectbox(
                "Fatura:", faturas_disp, format_func=_fmt_fat,
                disabled=(periodo != "Mês específico"), key="gc_filt_fatura",
            )
            mes_sel = fatura_sel
        else:
            def _fmt_mes_cic(m: str) -> str:
                base_lbl = f"{m[5:7]}/{m[:4]}" if len(m) >= 7 else m
                if eh_ciclo_ativo:
                    c_txt, _ = ciclo_fatura_texto(m, dia_virada, dia_venc)
                    return f"{base_lbl} ({c_txt})" if c_txt else base_lbl
                return base_lbl

            lbl_mes_sel = "Ciclo (virada cartão):" if eh_ciclo_ativo else "Mês:"
            mes_sel = st.selectbox(
                lbl_mes_sel, ciclos_disp, format_func=_fmt_mes_cic,
                disabled=(periodo != "Mês específico"), key="gc_filt_mes",
            )
    with f4:
        cats_f = st.multiselect("Categorias:", cats_todas, placeholder="Todas", key="gc_filt_cats")
    with f5:
        inc_ign = st.checkbox("Ver ignoradas", value=False, key="gc_filt_ign", help="Mostra pagamentos de fatura e itens marcados como ignorados.")

    if eh_so_pix or eh_so_boleto or eh_todas:
        st.markdown(
            "<style>"
            "div[class*='st-key-gc_barra_ciclo_cc']{"
            "background:rgba(15,32,60,0.72);border:1px solid rgba(56,189,248,0.34);"
            "border-radius:12px;padding:8px 14px 6px 14px;margin:2px 0 8px 0;"
            "}"
            "</style>",
            unsafe_allow_html=True,
        )
        with st.container(key="gc_barra_ciclo_cc"):
            if eh_todas:
                cc1, cc2 = st.columns([2.2, 0.55], vertical_alignment="bottom")
            else:
                cc1, cc_v, cc2 = st.columns([1.8, 0.72, 0.55], vertical_alignment="bottom")
            with cc1:
                lbl_chk_cic = (
                    f"Usar ciclo de virada do cartão (dia {dia_virada})"
                    if dia_virada > 0
                    else "Usar ciclo de virada do cartão (defina o dia ao lado)"
                )
                usar_ciclo_cc = st.checkbox(
                    lbl_chk_cic,
                    value=usar_ciclo_cc,
                    key="gc_chk_usar_ciclo_cc",
                    help="Alinha Pix, Boletos e Fixos à mesma janela de virada da fatura (ex.: dia 7 → 07/11 a 06/12 para o ciclo 12/2026), fechando o ciclo completo junto com o cartão.",
                )
                st.session_state["gastos_usar_ciclo_cc"] = usar_ciclo_cc
            if not eh_todas:
                with cc_v:
                    dia_virada = int(st.number_input(
                        "Dia virada:", min_value=0, max_value=31, value=dia_virada, step=1,
                        key="gc_inp_cic_virada",
                        help="Dia em que a fatura do cartão vira (ex.: 7). Sincronizado com o modo Cartão.",
                    ))
                    st.session_state["gastos_cc_dia_virada"] = dia_virada
            with cc2:
                if st.button("💾 Salvar", use_container_width=True, key="gc_btn_save_cic_cfg"):
                    salvar_fn()
                    st.toast("Configuração de ciclo salva!")
        eh_ciclo_ativo = bool(usar_ciclo_cc and dia_virada > 0)

    pix_ign_proprio = bool(st.session_state.get("gastos_pix_ign_proprio", True))
    pix_ign_cartao = bool(st.session_state.get("gastos_pix_ign_cartao", True))
    meu_nome_cpf = str(st.session_state.get("gastos_meu_nome_pix") or "")

    if eh_so_pix or eh_todas:
        st.markdown(
            "<style>"
            "div[class*='st-key-gc_barra_extra_pix']{"
            "background:rgba(15,32,60,0.85);border:1px solid rgba(46,232,108,0.32);"
            "border-radius:12px;padding:10px 14px 6px 14px;margin:2px 0 10px 0;"
            "}"
            "</style>",
            unsafe_allow_html=True,
        )
        with st.container(key="gc_barra_extra_pix"):
            px1, px2, px3, px4 = st.columns([1.15, 1.25, 1.35, 0.55], vertical_alignment="bottom")
            with px1:
                pix_ign_proprio = st.checkbox(
                    "Desconsiderar Pix para mim mesmo",
                    value=pix_ign_proprio,
                    key="gc_chk_pix_proprio",
                    help="Oculta Pix enviados para sua própria titularidade (CPF/nome via Open Finance, palavras-chave ou o campo ao lado).",
                )
                st.session_state["gastos_pix_ign_proprio"] = pix_ign_proprio
            with px2:
                pix_ign_cartao = st.checkbox(
                    "Desconsiderar Pix com cartão de crédito",
                    value=pix_ign_cartao,
                    key="gc_chk_pix_cartao",
                    help="Oculta Pix no crédito / Pix parcelado cobrados na fatura do cartão.",
                )
                st.session_state["gastos_pix_ign_cartao"] = pix_ign_cartao
            with px3:
                meu_nome_cpf = st.text_input(
                    "Seu nome ou CPF (detectar Pix próprio):",
                    value=meu_nome_cpf,
                    placeholder="Ex: Maria Silva ou 12345678900",
                    key="gc_inp_meu_nome_pix",
                    help="Separe múltiplos nomes/CPFs por vírgula. Também é preenchido automaticamente ao sincronizar Open Finance.",
                )
                st.session_state["gastos_meu_nome_pix"] = meu_nome_cpf
            with px4:
                if st.button("💾 Salvar", use_container_width=True, key="gc_btn_save_pix_cfg"):
                    salvar_fn()
                    st.toast("Preferências do filtro Pix salvas!")

    df, stats_filt = _filtrar_df(
        transacoes, periodo, mes_sel, origem_f, cats_f, inc_ign,
        fatura_sel=fatura_sel, cartao_sel=cartao_sel,
        pix_ign_proprio=pix_ign_proprio, pix_ign_cartao=pix_ign_cartao,
        meu_nome_cpf=meu_nome_cpf, retornar_stats=True,
        dia_virada=dia_virada, dia_venc=dia_venc, modo_fatura=modo_fatura,
        ign_pendentes=ign_pendentes, faturas_fechadas=faturas_fechadas,
        usar_ciclo_cc=eh_ciclo_ativo,
    )
    df_ev_base = _filtrar_df(
        transacoes, "Todo o período" if periodo == "Mês específico" else periodo,
        mes_sel, origem_f, cats_f, False,
        fatura_sel=fatura_sel, cartao_sel=cartao_sel,
        pix_ign_proprio=pix_ign_proprio, pix_ign_cartao=pix_ign_cartao,
        meu_nome_cpf=meu_nome_cpf,
        dia_virada=dia_virada, dia_venc=dia_venc, modo_fatura=modo_fatura,
        ign_pendentes=ign_pendentes, faturas_fechadas=faturas_fechadas,
        usar_ciclo_cc=eh_ciclo_ativo,
    )
    df = consolidar_antecipacoes_df(df, dia_virada=dia_virada, dia_venc=dia_venc, modo_fatura=modo_fatura)
    df_ev_base = consolidar_antecipacoes_df(df_ev_base, dia_virada=dia_virada, dia_venc=dia_venc, modo_fatura=modo_fatura)

    recs_df = df.to_dict("records") if not df.empty else []
    vals_eff = [valor_efetivo_tx(r) for r in recs_df]
    tot_debitos = round(sum(v for v in vals_eff if v >= 0.0), 2)
    tot_creditos = round(sum(-v for v in vals_eff if v < 0.0), 2)
    n_creditos = sum(1 for v in vals_eff if v < 0.0)
    n_debitos = len(recs_df) - n_creditos
    tot = round(tot_debitos - tot_creditos, 2)

    if eh_so_cartao and periodo == "Mês específico" and fatura_sel:
        lbl_f = f"{fatura_sel[5:7]}/{fatura_sel[:4]}"
        eh_fat_parcial = bool(faturas_fechadas) and (fatura_sel not in faturas_fechadas)
        info_cc_partes: list[str] = [f"<b>Fatura {lbl_f}{' (parcial/aberta)' if eh_fat_parcial else ''}</b>"]
        if modo_fatura == "virada" and dia_virada > 0:
            ciclo_txt, venc_txt = ciclo_fatura_texto(fatura_sel, dia_virada, dia_venc)
            if ciclo_txt:
                info_cc_partes.append(f"Ciclo: <b>{ciclo_txt}</b>")
            if venc_txt:
                info_cc_partes.append(f"Venc.: <b>{venc_txt}</b>")
        elif fatura_sel in venc_por_fatura:
            vf = venc_por_fatura[fatura_sel]
            info_cc_partes.append(f"Venc.: <b>{vf[8:10]}/{vf[5:7]}/{vf[:4]}</b>")
        elif eh_fat_parcial and dia_venc > 0:
            info_cc_partes.append(f"Prev. venc.: <b>{dia_venc:02d}/{fatura_sel[5:7]}/{fatura_sel[:4]}</b>")
        elif not tem_fatura_real:
            info_cc_partes.append(
                "<span style='color:#94a3b8;'>Defina o Dia de virada (ex.: 7) e Dia de vencimento (ex.: 14) acima ou re-sincronize o Open Finance.</span>"
            )
        if tot_creditos > 0.0:
            info_cc_partes.append(f"<span style='color:#4ade80;'>Estornos/créditos: <b>−R$ {fmt_brl(tot_creditos)}</b></span>")
        enc_tot = float(encargos_por_fatura.get(fatura_sel) or 0.0)
        if enc_tot > 0.0:
            info_cc_partes.append(f"<span style='color:#94a3b8;'>Encargos/IOF (/bills): R$ {fmt_brl(enc_tot)}</span>")
        of_tot = float(oficial_por_fatura.get(fatura_sel) or 0.0)
        if of_tot > 0.0:
            dif = tot - of_tot
            if abs(dif) <= 0.50:
                info_cc_partes.append(f"<span style='color:#4ade80;'>Oficial banco: <b>R$ {fmt_brl(of_tot)}</b> ✓</span>")
            else:
                sinal = "+" if dif > 0 else "−"
                info_cc_partes.append(
                    f"<span style='color:#fbbf24;'>Oficial banco: <b>R$ {fmt_brl(of_tot)}</b> (Δ {sinal}R$ {fmt_brl(abs(dif))})</span>"
                )
        elif eh_fat_parcial and fatura_sel == fat_atual_calc:
            saldos_cc_map = st.session_state.get("gastos_saldos_cc_of") or {}
            if cartao_sel != "Todos":
                saldo_ab = float(saldos_cc_map.get(cartao_sel) or 0.0)
            else:
                saldo_ab = sum(float(v or 0.0) for v in saldos_cc_map.values())
            if saldo_ab > 0.0:
                dif_ab = tot - saldo_ab
                if abs(dif_ab) <= 0.50:
                    info_cc_partes.append(f"<span style='color:#4ade80;'>Saldo aberto banco: <b>R$ {fmt_brl(saldo_ab)}</b> ✓</span>")
                else:
                    sinal_ab = "+" if dif_ab > 0 else "−"
                    info_cc_partes.append(
                        f"<span style='color:#fbbf24;'>Saldo aberto banco: <b>R$ {fmt_brl(saldo_ab)}</b> (Δ {sinal_ab}R$ {fmt_brl(abs(dif_ab))} — confira pré-autorizações/ajustes em Editar)</span>"
                    )
        if stats_filt["n_pend"] > 0:
            verb = "Ocultos" if (ign_pendentes and not eh_fat_parcial) else "Incluídos"
            info_cc_partes.append(
                f"<span style='color:#94a3b8;'>{verb}: {stats_filt['n_pend']} pendente(s) (R$ {fmt_brl(stats_filt['val_pend'])})</span>"
            )
        st.markdown(
            "<div style='font-size:12px;color:#e2e8f0;margin:-4px 0 8px 4px;'>"
            "📅 " + " · ".join(info_cc_partes) + "</div>",
            unsafe_allow_html=True,
        )

    if eh_ciclo_ativo and periodo == "Mês específico" and mes_sel:
        cic_txt_info, venc_txt_info = ciclo_fatura_texto(mes_sel, dia_virada, dia_venc)
        partes_cic = [f"<b>Ciclo {mes_sel[5:7]}/{mes_sel[:4]}</b>"]
        if cic_txt_info:
            partes_cic.append(f"Período: <b>{cic_txt_info}</b> (virada dia {dia_virada})")
        if venc_txt_info:
            partes_cic.append(f"Venc.: <b>{venc_txt_info}</b>")
        st.markdown(
            "<div style='font-size:12px;color:#e2e8f0;margin:-4px 0 8px 4px;'>"
            "🔄 " + " · ".join(partes_cic) + "</div>",
            unsafe_allow_html=True,
        )

    if (eh_so_pix or eh_todas) and (stats_filt["n_proprio"] > 0 or stats_filt["n_cartao"] > 0):
        ocult_partes: list[str] = []
        if stats_filt["n_proprio"] > 0:
            ocult_partes.append(f"<b>{stats_filt['n_proprio']}</b> Pix para você mesmo (<b>R$ {fmt_brl(stats_filt['val_proprio'])}</b>)")
        if stats_filt["n_cartao"] > 0:
            ocult_partes.append(f"<b>{stats_filt['n_cartao']}</b> Pix no cartão de crédito (<b>R$ {fmt_brl(stats_filt['val_cartao'])}</b>)")
        st.markdown(
            "<div style='font-size:12px;color:#cbd5e1;margin:-4px 0 8px 4px;'>"
            "🚫 Desconsiderados neste filtro: " + " · ".join(ocult_partes) + "</div>",
            unsafe_allow_html=True,
        )

    n_tx = len(df)
    if eh_so_pix and not df.empty:
        mask_pix_cc = [eh_pix_cartao_transacao(r) for r in recs_df]
        tot_k2 = float(sum(valor_efetivo_tx(r) for r, m in zip(recs_df, mask_pix_cc) if m))
        tot_k3 = round(tot - tot_k2, 2)
        lbl_k1 = "⚡ Total em Pix"
        sub_k1 = f"{n_tx} lançamento(s)"
        lbl_k2 = "💳 Pix no Crédito"
        sub_k2 = f"{fmt_brl(tot_k2 / tot * 100.0 if tot else 0.0, 1)}% do total"
        lbl_k3 = "🏦 Pix Direto (Conta)"
        sub_k3 = f"{fmt_brl(tot_k3 / tot * 100.0 if tot else 0.0, 1)}% do total"
        val_k2_txt = f"R$ {fmt_brl(tot_k2)}"
        val_k3_txt = f"R$ {fmt_brl(tot_k3)}"
    elif eh_so_cartao:
        lbl_k1 = (
            f"💳 Fatura {fatura_sel[5:7]}/{fatura_sel[:4]}{' (parcial)' if (bool(faturas_fechadas) and fatura_sel not in faturas_fechadas) else ''}"
            if (periodo == "Mês específico" and fatura_sel)
            else "💳 Total no Cartão"
        )
        sub_k1 = f"{n_debitos} compra(s)" + (f" · {n_creditos} abatimento(s)" if n_creditos else "")
        lbl_k2 = "💳 Cartão de Crédito"
        sub_k2 = "100,0% no crédito (líquido)" if tot > 0 else "Sem gastos"
        lbl_k3 = "↩️ Estornos / Descontos"
        sub_k3 = f"Bruto R$ {fmt_brl(tot_debitos)} − R$ {fmt_brl(tot_creditos)}" if tot_creditos > 0 else "Sem abatimentos"
        val_k2_txt = f"R$ {fmt_brl(tot)}"
        val_k3_txt = f"−R$ {fmt_brl(tot_creditos)}" if tot_creditos > 0 else "R$ 0,00"
    elif eh_so_boleto:
        tot_k2 = float(sum(valor_efetivo_tx(r) for r in recs_df if r.get("origem") == "of_bank"))
        tot_k3 = round(tot - tot_k2, 2)
        lbl_k1 = "📄 Total em Boletos"
        sub_k1 = f"{n_tx} lançamento(s)"
        lbl_k2 = "🏦 Boletos (Conta / OF)"
        sub_k2 = f"{fmt_brl(tot_k2 / tot * 100.0 if tot else 0.0, 1)}% do total"
        lbl_k3 = "🧾 Manuais / Fixos"
        sub_k3 = f"{fmt_brl(tot_k3 / tot * 100.0 if tot else 0.0, 1)}% do total"
        val_k2_txt = f"R$ {fmt_brl(tot_k2)}"
        val_k3_txt = f"R$ {fmt_brl(tot_k3)}"
    else:
        tot_k2 = float(sum(valor_efetivo_tx(r) for r in recs_df if r.get("forma_pagamento") == "Cartão de Crédito"))
        tot_k3 = round(tot - tot_k2, 2)
        lbl_k1 = "💸 Total de Gastos"
        sub_k1 = f"{n_tx} lançamento(s)"
        lbl_k2 = "💳 Cartão de Crédito"
        sub_k2 = f"{fmt_brl(tot_k2 / tot * 100.0 if tot else 0.0, 1)}% do total"
        lbl_k3 = "⚡ Pix, Fixos & Boletos"
        sub_k3 = f"{fmt_brl(tot_k3 / tot * 100.0 if tot else 0.0, 1)}% do total"
        val_k2_txt = f"R$ {fmt_brl(tot_k2)}"
        val_k3_txt = f"R$ {fmt_brl(tot_k3)}"

    df_liq_kpi = _df_liquido_para_graficos(df)
    ticket = (tot / n_debitos) if n_debitos else 0.0
    if not df_liq_kpi.empty and tot > 0.0:
        n_dias = max(1, (pd.to_datetime(df_liq_kpi["data"]).max() - pd.to_datetime(df_liq_kpi["data"]).min()).days + 1)
        grp_top = df_liq_kpi.groupby("categoria")["valor"].sum().sort_values(ascending=False)
        top_cat = grp_top.index[0]
        top_val = float(grp_top.iloc[0])
        top_pct = (top_val / tot * 100.0) if tot > 0 else 0.0
    else:
        n_dias, top_cat, top_val, top_pct = 1, "—", 0.0, 0.0

    st.markdown(
        "<div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;margin:8px 0 14px 0;'>"
        + _card_kpi(lbl_k1, f"R$ {fmt_brl(tot)}", sub_k1, "rgba(59,130,246,0.42)", "#93c5fd")
        + _card_kpi(lbl_k2, val_k2_txt, sub_k2, "rgba(99,102,241,0.42)", "#a5b4fc")
        + _card_kpi(lbl_k3, val_k3_txt, sub_k3, "rgba(34,197,94,0.42)", "#86efac")
        + _card_kpi(f"{icones_map.get(top_cat, '🏆')} Maior Categoria", f"{fmt_brl(top_pct, 1)}%" if (tot > 0.0 and not df_liq_kpi.empty) else "—", f"{top_cat} · R$ {fmt_brl(top_val)}", "rgba(249,115,22,0.42)", "#fdba74")
        + _card_kpi("📅 Média / Ticket", f"R$ {fmt_brl(tot / n_dias)}/dia", f"Ticket médio: R$ {fmt_brl(ticket)}", "rgba(168,85,247,0.42)", "#d8b4fe")
        + "</div>",
        unsafe_allow_html=True,
    )

    if eh_so_boleto and df.empty:
        outros_bank = [
            t for t in transacoes
            if t.get("origem") == "of_bank" and not eh_pix_transacao(t)
        ]
        if outros_bank:
            outros_bank.sort(key=lambda x: str(x.get("data") or ""), reverse=True)
            with st.expander(f"🔎 Diagnóstico: ver {len(outros_bank)} saída(s) da conta (OF) não classificadas como Pix/Boleto", expanded=False):
                df_diag = pd.DataFrame([
                    {
                        "Data": str(x.get("data") or ""),
                        "Valor (R$)": float(x.get("valor") or 0.0),
                        "Forma": str(x.get("forma_pagamento") or ""),
                        "Descrição": str(x.get("descricao") or ""),
                        "Cat. Pluggy": str(x.get("pluggy_cat") or ""),
                        "Op. Type / Obs": str(x.get("obs") or ""),
                        "Conta": str(x.get("conta") or ""),
                    }
                    for x in outros_bank[:80]
                ])
                st.dataframe(df_diag, hide_index=True, use_container_width=True)
        else:
            st.caption("ℹ️ Nenhuma saída bancária (OF) além de Pix foi encontrada nos dados salvos. Clique em **⚡ Puxar Gastos do Open Finance** (com *Incluir saídas da conta corrente* marcado).")

    st1, st2, st3, st4 = st.tabs([
        "📊 Gráficos & Análises",
        "➕ Adicionar & Pix Fixos",
        f"✏️ Editar Lançamentos ({n_tx})",
        "🎯 Metas & Orçamento",
    ])
    with st1:
        _render_subtab_graficos(
            df, df_ev_base, st.session_state.get("gastos_metas_cat") or {},
            coluna_tempo="fatura" if eh_so_cartao else "data",
            dia_virada=dia_virada, dia_venc=dia_venc, modo_fatura=modo_fatura,
        )
    with st2:
        _render_subtab_adicionar(mes_sel if periodo == "Mês específico" else mes_atual, salvar_fn)
    with st3:
        _render_subtab_editar(
            df, salvar_fn,
            dia_virada=dia_virada, dia_venc=dia_venc, modo_fatura=modo_fatura,
        )
    with st4:
        _render_subtab_metas(df, salvar_fn)