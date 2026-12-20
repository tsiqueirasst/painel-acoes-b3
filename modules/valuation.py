"""Modelos de valuation, preço justo/teto e formatação de faixas de preço (B3)."""

import html
import math

from modules.ranking_filtros import _norm_txt, fmt_num


def calcular_graham(lpa, vpa, roe, eh_ciclica: bool = False) -> float | None:
    """Graham ajustado pelo ROE (Ke 14%).

    ROE baixo penaliza até 0,40; compounders não cíclicos com ROE > 16% têm prêmio moderado até 1,65.
    """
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


def calcular_bazin(dpa: float | None, yield_exigido: float = 0.065) -> float | None:
    """Método Décio Bazin: preço-teto = DPA / yield_exigido."""
    if dpa is None or float(dpa) <= 0.0 or yield_exigido <= 0.0:
        return None
    return float(dpa) / float(yield_exigido)


def calcular_yield_exigido_bazin_dinamico(selic_aa: float | None) -> float:
    """Yield exigido para Bazin Dinâmico entre 8,0% e 10,5% alinhado ao custo de capital."""
    if selic_aa and float(selic_aa) > 0:
        ntnb_est = 0.045 + max(0.0, (float(selic_aa) - 10.0) * 0.004)
        return max(0.080, min(0.105, ntnb_est + 0.030))
    return 0.090


def calcular_gordon_pvp(vpa: float | None, roe: float | None) -> float | None:
    """Modelo de Gordon simplificado via P/VP justo para bancos e seguradoras."""
    if vpa is None or float(vpa) <= 0.0:
        return None
    pvp_justo = max(0.40, min(2.00, (float(roe) - 5.0) / 9.0)) if roe is not None else 1.0
    return float(vpa) * pvp_justo


def calcular_pt_ev_ebitda(
    cotacao: float,
    ev_ebitda: float | None,
    mult_alvo_ev: float,
    div_liq_ebitda: float | None = None,
    div_liq_mkt_ratio: float | None = None,
) -> float | None:
    """Estima preço justo por EV/EBITDA alvo descontando dívida líquida por ação."""
    if cotacao <= 0 or ev_ebitda is None or float(ev_ebitda) <= 0:
        return None
    div_liq_acao = None
    if div_liq_mkt_ratio is not None:
        cand_div = cotacao * float(div_liq_mkt_ratio)
        ev_acao_cand = cotacao + cand_div
        if ev_acao_cand > 0 and (
            div_liq_ebitda is None
            or abs((cand_div / (ev_acao_cand / float(ev_ebitda))) - float(div_liq_ebitda)) <= 3.0
        ):
            div_liq_acao = cand_div
    if div_liq_acao is None and div_liq_ebitda is not None and (float(ev_ebitda) - float(div_liq_ebitda)) > 0.5:
        ebitda_acao_est = cotacao / (float(ev_ebitda) - float(div_liq_ebitda))
        div_liq_acao = ebitda_acao_est * float(div_liq_ebitda)
    if div_liq_acao is not None:
        ev_acao_atual = cotacao + div_liq_acao
        if ev_acao_atual > 0:
            ebitda_acao = ev_acao_atual / float(ev_ebitda)
            pt_ev_calc = (mult_alvo_ev * ebitda_acao) - div_liq_acao
            if pt_ev_calc >= cotacao * 0.25:
                return float(pt_ev_calc)
    elif div_liq_ebitda is None:
        return cotacao * (mult_alvo_ev / float(ev_ebitda))
    return None


def calc_ms(preco_calc: float | None, cotacao: float) -> float | None:
    """Margem de segurança percentual (simétrica quando cotação > preço justo)."""
    if preco_calc is None or preco_calc <= 0:
        return None
    if preco_calc >= cotacao or cotacao <= 0:
        return ((preco_calc - cotacao) / preco_calc) * 100
    return ((preco_calc - cotacao) / cotacao) * 100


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
    pj_ref_fp = r.get("pt_justo_consolidado")
    pj_f_fp = float(pj_ref_fp) if (pj_ref_fp and float(pj_ref_fp) > 0.0) else None
    if teto_f is not None and sobre_f is not None and pj_f_fp is not None:
        pct_teto_fp = int(round((teto_f / pj_f_fp) * 100.0))
        pct_sobre_fp = int(round((sobre_f / pj_f_fp) * 100.0))
        suf_cic_fp = " (cíclica)" if eh_ciclica_fp else ""
        regra_sp_lbl = f"Preço Justo Consolidado: teto {pct_teto_fp}% / sobrepreço {pct_sobre_fp}%{suf_cic_fp}"
    else:
        regra_sp_lbl = (
            "Preço Justo Consolidado: teto 80% / sobrepreço 110% (cíclica)"
            if eh_ciclica_fp
            else "Preço Justo Consolidado: teto 85% / sobrepreço 115%"
        )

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