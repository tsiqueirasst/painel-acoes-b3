"""Geradores de gráficos Plotly e visualizações SVG/HTML pesadas do Painel B3."""

import html
import math

import plotly.graph_objects as go

from modules.ranking_filtros import fmt_num


def _brl_sinal(v: float) -> str:
    return f"R$ {'-' if v < 0 else ''}{fmt_num(abs(v))}"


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


def _barra_svg(
    x: float, larg: float, y0: float, y1: float, cor: str, arred_topo: bool = False, arred_base: bool = False
) -> str:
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


def html_grafico_evolucao(
    labels: list[str],
    aplicado: list[float],
    ganho_bruto: list[float],
    ganho_liq: list[float],
    barras_liquido: bool = False,
    fgts: float = 0.0,
    cartao: float = 0.0,
    prev_inicial: tuple[float, float, float] | None = None,
    fgts_por_mes: list[float] | None = None,
    prev_fgts_0: float = 0.0,
    divs_bruto: list[float] | None = None,
    divs_liq: list[float] | None = None,
    prev_divs_0: tuple[float, float] = (0.0, 0.0),
) -> str:
    """Gráfico no estilo do Investidor 10. As barras seguem Bruto ou Líquido; o balão mostra os dois lado a lado."""
    cor_ap, cor_gn = "#2fc97e", "#98e9c1"
    ganho = ganho_liq if barras_liquido else ganho_bruto
    W, H, ML, MR, MT, MB = 760, 326, 68, 12, 10, 42
    cor_aj = "#8b5cf6"
    n = max(1, len(labels))
    if fgts_por_mes is not None and len(fgts_por_mes) == len(labels):
        fgts_bars = [max(0.0, float(v or 0.0)) for v in fgts_por_mes]
    else:
        fgts_bars = [max(0.0, float(fgts)) if idx_b == len(labels) - 1 else 0.0 for idx_b in range(len(labels))]
    has_fgts_any = any(v > 0.0 for v in fgts_bars)
    tem_aj = has_fgts_any or float(cartao) > 0.0
    topos = []
    bases = []
    for idx_b, (a, g, fg_b) in enumerate(zip(aplicado, ganho, fgts_bars)):
        ct_b = float(cartao) if idx_b == len(labels) - 1 else 0.0
        net_b = fg_b - ct_b
        topos.append(a + max(g, 0.0) + max(net_b, 0.0))
        bases.append(min(g, 0.0) + min(net_b, 0.0))
    lo, hi, passo = _escala_eixo(min(bases or [0.0]), max(topos or [0.0]))
    y = lambda v: MT + (hi - v) / (hi - lo) * (H - MT - MB)
    partes = [f"<svg class='pc-chart' viewBox='0 0 {W} {H}' role='img' aria-label='Evolução do patrimônio'>"]
    for i in range(int(round((hi - lo) / passo)) + 1):
        v = lo + i * passo
        partes.append(
            f"<line x1='{ML}' x2='{W - MR}' y1='{y(v):.1f}' y2='{y(v):.1f}' stroke='{'#7d7f86' if abs(v) < 1e-6 else '#3a3b40'}' stroke-width='1'/>"
            f"<text x='{ML - 10}' y='{y(v) + 3.5:.1f}' text-anchor='end' font-size='10.5' fill='#9ea0a8'>{_rotulo_eixo(v)}</text>"
        )
    slot = (W - ML - MR) / n
    larg = min(40.0, slot * 0.72)
    passo_lb = max(1, math.ceil(n / 18))
    tw = 394
    tooltips = []
    divs_b_list = [max(0.0, float(v or 0.0)) for v in divs_bruto] if divs_bruto is not None else [0.0] * n
    divs_l_list = [max(0.0, float(v or 0.0)) for v in divs_liq] if divs_liq is not None else [0.0] * n
    if has_fgts_any and float(cartao) > 0.0:
        lbl_aj = "Patrimônio com FGTS (- Cartão)"
    elif has_fgts_any:
        lbl_aj = "Patrimônio com FGTS"
    else:
        lbl_aj = "Patrim. (- Cartão)"

    def _fmt_delta_svg(dv: float | None, base_pct: float | None, sufixo: str) -> tuple[str, str]:
        if dv is None:
            return "#9ea0a8", "— (1º mês)"
        rnd = round(float(dv), 2)
        pct_txt = ""
        if base_pct is not None and abs(float(base_pct)) > 0.01:
            pct = (float(dv) / float(base_pct)) * 100.0
            pct_rnd = round(pct, 2)
            s_p = "+" if pct_rnd > 0 else ("-" if pct_rnd < 0 else "")
            pct_txt = f" ({s_p}{fmt_num(abs(pct), 2)}%)"
        if rnd > 0:
            return "#2fe6b5", f"▲ +R$ {fmt_num(abs(dv))}{pct_txt} {sufixo}".strip()
        if rnd < 0:
            return "#ff6b6b", f"▼ -R$ {fmt_num(abs(dv))}{pct_txt} {sufixo}".strip()
        return "#9ea0a8", f"R$ 0,00{pct_txt} {sufixo}".strip()

    for i, (lb, a, g, gb, gl) in enumerate(zip(labels, aplicado, ganho, ganho_bruto, ganho_liq)):
        cx = ML + slot * (i + 0.5)
        x = cx - larg / 2
        fgts_i = fgts_bars[i] if i < len(fgts_bars) else 0.0
        cartao_i = float(cartao) if i == n - 1 else 0.0
        net_aj = fgts_i - cartao_i
        extra_aj = (fgts_i > 0.0) or (cartao_i > 0.0)
        aj_cima = extra_aj and net_aj > 0
        aj_baixo = extra_aj and net_aj < 0
        barras = _barra_svg(x, larg, y(a), y(0), cor_ap, arred_topo=(g <= 0 and not aj_cima))
        if g > 0:
            barras += _barra_svg(x, larg, y(a + g), y(a), cor_gn, arred_topo=not aj_cima)
        elif g < 0:
            barras += _barra_svg(x, larg, y(0), y(g), cor_gn, arred_base=not aj_baixo)
        if aj_cima:
            topo_b = a + max(g, 0.0)
            barras += _barra_svg(x, larg, y(topo_b + net_aj), y(topo_b), cor_aj, arred_topo=True)
        elif aj_baixo:
            base_b = min(g, 0.0)
            barras += _barra_svg(x, larg, y(base_b), y(base_b + net_aj), cor_aj, arred_base=True)
        partes.append(barras)
        partes.append(f"<line x1='{cx:.1f}' x2='{cx:.1f}' y1='{H - MB}' y2='{H - MB + 4}' stroke='#7d7f86'/>")
        if (n - 1 - i) % passo_lb == 0:
            partes.append(
                f"<text transform='translate({cx + 4:.1f},{H - MB + 16}) rotate(-40)' text-anchor='end' font-size='10.5' fill='#9ea0a8'>{lb}</text>"
            )

        db_cur = divs_b_list[i] if i < len(divs_b_list) else 0.0
        dl_cur = divs_l_list[i] if i < len(divs_l_list) else 0.0
        if i > 0:
            ap_ant, gb_ant, gl_ant = aplicado[i - 1], ganho_bruto[i - 1], ganho_liq[i - 1]
            fgts_ant = fgts_bars[i - 1] if (i - 1) < len(fgts_bars) else 0.0
            db_ant = divs_b_list[i - 1] if (i - 1) < len(divs_b_list) else 0.0
            dl_ant = divs_l_list[i - 1] if (i - 1) < len(divs_l_list) else 0.0
            tem_ant = True
        elif prev_inicial is not None:
            ap_ant, gb_ant, gl_ant = prev_inicial
            fgts_ant = max(0.0, float(prev_fgts_0 or 0.0))
            db_ant = max(0.0, float((prev_divs_0 or (0.0, 0.0))[0] or 0.0))
            dl_ant = max(0.0, float((prev_divs_0 or (0.0, 0.0))[1] or 0.0))
            tem_ant = True
        else:
            ap_ant = gb_ant = gl_ant = fgts_ant = db_ant = dl_ant = 0.0
            tem_ant = False

        pat_b_ant = ap_ant + gb_ant
        pat_l_ant = ap_ant + gl_ant
        aporte_mes = max(0.0, a - ap_ant)
        base_gn_b = (pat_b_ant + aporte_mes) if pat_b_ant > 0.01 else a
        base_gn_l = (pat_l_ant + aporte_mes) if pat_l_ant > 0.01 else a

        luc_b = gb + db_cur
        luc_l = gl + dl_cur
        luc_b_ant = gb_ant + db_ant
        luc_l_ant = gl_ant + dl_ant

        dif_pat_b = ((a + gb) - pat_b_ant) if tem_ant else None
        dif_pat_l = ((a + gl) - pat_l_ant) if tem_ant else None
        dif_ap = (a - ap_ant) if tem_ant else None
        dif_luc_b = (luc_b - luc_b_ant) if tem_ant else None
        dif_luc_l = (luc_l - luc_l_ant) if tem_ant else None

        linhas = [
            ("Patrimônio Investido", "#34498f", a + gb, a + gl, dif_pat_b, dif_pat_l, pat_b_ant, pat_l_ant, "vs ant.", None),
            ("Valor aplicado", cor_ap, a, a, dif_ap, dif_ap, ap_ant, ap_ant, "vs ant.", None),
            ("Lucro", cor_gn, luc_b, luc_l, dif_luc_b, dif_luc_l, base_gn_b, base_gn_l, "no mês", ((gb, db_cur), (gl, dl_cur))),
        ]
        if extra_aj:
            lbl_aj_i = "Patrimônio com FGTS (- Cartão)" if (fgts_i > 0.0 and cartao_i > 0.0) else ("Patrimônio com FGTS" if fgts_i > 0.0 else "Patrim. (- Cartão)")
            aj_b = max(0.0, a + gb + net_aj)
            aj_l = max(0.0, a + gl + net_aj)
            aj_b_ant = max(0.0, pat_b_ant + fgts_ant)
            aj_l_ant = max(0.0, pat_l_ant + fgts_ant)
            dif_aj_b = (aj_b - aj_b_ant) if tem_ant else None
            dif_aj_l = (aj_l - aj_l_ant) if tem_ant else None
            linhas.append((
                lbl_aj_i, cor_aj,
                aj_b, aj_l,
                dif_aj_b, dif_aj_l, aj_b_ant, aj_l_ant, "vs ant.", None,
            ))

        th = 58 + sum(((43 if (suf and tem_ant) else 31) + (28 if sub_det else 0)) for _, _, _, _, _, _, _, _, suf, sub_det in linhas) + 8
        tx = cx - tw - 12 if cx - tw - 12 >= 2 else min(cx + 12, W - tw - 2)
        c1, c2 = tx + 14, tx + 202
        tip = [
            f"<rect x='{tx:.1f}' y='{MT}' width='{tw}' height='{th}' rx='9' fill='#111219' style='filter:drop-shadow(0 5px 10px rgba(0,0,0,.55));'/>",
            f"<text x='{c1:.1f}' y='{MT + 21}' font-size='13' font-weight='700' fill='#fff'>{lb}</text>",
            f"<text x='{c1:.1f}' y='{MT + 40}' font-size='10' font-weight='700' fill='#ff6b6b'>BRUTO</text>",
            f"<text x='{c2:.1f}' y='{MT + 40}' font-size='10' font-weight='700' fill='#60a5fa'>LÍQUIDO</text>",
        ]
        ly = MT + 58
        for nome, cor_q, vb, vl, db, dl, bb, bl_base, suf, sub_det in linhas:
            for col_i, (cx_col, valor, dv, b_pct) in enumerate(((c1, vb, db, bb), (c2, vl, dl, bl_base))):
                tip.append(
                    f"<rect x='{cx_col:.1f}' y='{ly - 8}' width='9' height='9' rx='1.5' fill='{cor_q}'/>"
                    f"<text x='{cx_col + 15:.1f}' y='{ly}' font-size='10' fill='#c4c6ce'>{nome}</text>"
                    f"<text x='{cx_col:.1f}' y='{ly + 15}' font-size='11.5' font-weight='700' fill='#fff'>{_brl_sinal(valor)}</text>"
                )
                if suf and tem_ant:
                    cor_d, txt_d = _fmt_delta_svg(dv, b_pct, suf)
                    tip.append(
                        f"<text x='{cx_col:.1f}' y='{ly + 28}' font-size='9' font-weight='600' fill='{cor_d}'>{txt_d}</text>"
                    )
                if sub_det:
                    gc_v, dv_v = sub_det[col_i]
                    y_sub = ly + (42 if (suf and tem_ant) else 29)
                    cor_gc = "#2fe6b5" if round(gc_v, 2) >= 0 else "#ff6b6b"
                    tip.append(
                        f"<line x1='{cx_col + 2:.1f}' x2='{cx_col + 2:.1f}' y1='{y_sub - 9}' y2='{y_sub + 15}' stroke='rgba(148,163,184,0.35)' stroke-width='1.4'/>"
                        f"<text x='{cx_col + 6:.1f}' y='{y_sub}' font-size='9' fill='#9ea0a8'>Ganho de Capital: <tspan font-weight='700' fill='{cor_gc}'>{_brl_sinal(gc_v)}</tspan></text>"
                        f"<text x='{cx_col + 6:.1f}' y='{y_sub + 13}' font-size='9' fill='#9ea0a8'>Dividendos Recebidos: <tspan font-weight='700' fill='#e2e8f0'>R$ {fmt_num(dv_v)}</tspan></text>"
                    )
            ly += (43 if (suf and tem_ant) else 31) + (28 if sub_det else 0)
        tooltips.append(
            f"<g class='pc-col'><rect x='{cx - slot / 2:.1f}' y='{MT}' width='{slot:.1f}' height='{H - MT - MB}' fill='transparent'/>"
            f"<g class='pc-tip'><line x1='{cx:.1f}' x2='{cx:.1f}' y1='{MT}' y2='{H - MB}' stroke='#8b8d96' stroke-dasharray='4 3'/>"
            f"{''.join(tip)}</g></g>"
        )
    partes.extend(tooltips)
    partes.append("</svg>")
    return (
        f"<div class='pc-legenda'><span><i style='background:{cor_ap};'></i>Valor aplicado</span>"
        f"<span><i style='background:{cor_gn};'></i>Ganho de Capital</span>"
        + (f"<span><i style='background:{cor_aj};'></i>{lbl_aj}</span>" if tem_aj else "")
        + "</div>" + "".join(partes)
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


def criar_fig_ibov(
    serie,
    periodo_sel: str,
    p_fim: float,
    ref_val: float,
    cor_ln: str,
    fill_ln: str,
    y_lo: float,
    y_hi: float,
    ticks_ib: list[float],
) -> go.Figure:
    """Constrói o gráfico Plotly do Ibovespa no estilo Google Finance."""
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
    return fig_ib


def criar_fig_pilares_juntos(
    itens_vis: list[dict],
    pilares_spec: list,
    cor_por_tk: dict[str, str],
    ref_item: dict | None,
    ref_tk: str | None,
    tipo_graf_pil: str,
    vis_pil_tr,
    calc_diff_fn,
) -> go.Figure:
    """Constrói o gráfico comparativo dos pilares do score (Barras Agrupadas ou Radar)."""
    xs_pil = [p[0] for p in pilares_spec]
    ref_pil_vals = [p[1](ref_item) for p in pilares_spec] if ref_item is not None else None
    fig_pil = go.Figure()
    for r in itens_vis:
        tk_r = r["ticker"]
        ys_pil = [round(p[1](r), 1) for p in pilares_spec]
        cor_s = cor_por_tk.get(tk_r, "#3b82f6")
        if ref_pil_vals is not None:
            if tk_r == ref_tk:
                cd_pil = ["<br><span style='color:#60a5fa'>🎯 Referência</span>" for _ in ys_pil]
            else:
                cd_pil = []
                for y_v, y_rf in zip(ys_pil, ref_pil_vals):
                    dv_p, c_p, _ = calc_diff_fn(y_v, y_rf, "num1", "maior")
                    cd_pil.append(f"<br><span style='color:{c_p}'>vs. {html.escape(ref_tk)}: {html.escape(dv_p)}</span>")
        else:
            cd_pil = ["" for _ in ys_pil]

        if tipo_graf_pil == "Radar":
            fig_pil.add_trace(
                go.Scatterpolar(
                    r=ys_pil + [ys_pil[0]],
                    theta=xs_pil + [xs_pil[0]],
                    fill="toself",
                    opacity=0.62,
                    name=tk_r,
                    visible=vis_pil_tr,
                    line=dict(color=cor_s, width=2.2),
                    customdata=cd_pil + [cd_pil[0]],
                    hovertemplate=f"<b>{html.escape(tk_r)}</b><br>%{{theta}}: <b>%{{r:.1f}}</b>%{{customdata}}<extra></extra>",
                )
            )
        else:
            fig_pil.add_trace(
                go.Bar(
                    x=xs_pil,
                    y=ys_pil,
                    name=tk_r,
                    visible=vis_pil_tr,
                    marker_color=cor_s,
                    customdata=cd_pil,
                    hovertemplate=f"<b>{html.escape(tk_r)}</b><br>%{{x}}: <b>%{{y:.1f}}</b>%{{customdata}}<extra></extra>",
                )
            )
    if tipo_graf_pil == "Radar":
        fig_pil.update_layout(
            height=380,
            margin=dict(l=40, r=40, t=40, b=30),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            polar=dict(
                bgcolor="rgba(0,0,0,0)",
                radialaxis=dict(visible=True, range=[0, 100], gridcolor="rgba(148,163,184,0.20)"),
                angularaxis=dict(gridcolor="rgba(148,163,184,0.20)"),
            ),
            legend=dict(orientation="h", yanchor="bottom", y=1.04, xanchor="left", x=0),
        )
    else:
        fig_pil.update_layout(
            height=330,
            barmode="group",
            margin=dict(l=14, r=14, t=38, b=28),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            hovermode="x unified",
            yaxis=dict(range=[0, 108], showgrid=True, gridcolor="rgba(148,163,184,0.14)"),
            xaxis=dict(showgrid=False),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        )
    return fig_pil


def criar_fig_pilares_separado(
    r: dict,
    pilares_spec: list,
    cor_s: str,
    ref_pil_vals: list[float] | None,
    ref_tk: str | None,
) -> go.Figure:
    """Constrói o gráfico individual de pilares do score para um ativo no modo separado."""
    tk_r = r["ticker"]
    xs_pil = [p[0] for p in pilares_spec]
    ys_pil = [round(p[1](r), 1) for p in pilares_spec]
    fig_ps = go.Figure(
        go.Bar(
            x=xs_pil,
            y=ys_pil,
            marker_color=cor_s,
            name=tk_r,
            text=[f"{v:.0f}" for v in ys_pil],
            textposition="outside",
        )
    )
    if ref_pil_vals is not None and tk_r != ref_tk:
        fig_ps.add_trace(
            go.Scatter(
                x=xs_pil,
                y=ref_pil_vals,
                mode="lines+markers",
                name=f"{ref_tk} (Ref)",
                line=dict(color="#94a3b8", width=1.6, dash="dot"),
            )
        )
    fig_ps.update_layout(
        height=255,
        margin=dict(l=12, r=12, t=22, b=30),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        showlegend=(ref_pil_vals is not None and tk_r != ref_tk),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        yaxis=dict(range=[0, 114], showgrid=True, gridcolor="rgba(148,163,184,0.14)"),
        xaxis=dict(showgrid=False),
    )
    return fig_ps


def criar_fig_historico_juntos(
    itens_vis: list[dict],
    hf_idx: dict,
    ordem_pers_hf: list[str],
    ch_hf_g: str,
    fmt_hf_g: str,
    dir_hf_g: str,
    cor_por_tk: dict[str, str],
    ref_tk: str | None,
    vis_hf_tr,
    ok_cmp_fn,
    fmt_cmp_val_fn,
    calc_diff_fn,
    fmt_diff_media_fn,
) -> go.Figure:
    """Constrói o gráfico comparativo do histórico fundamentalista CVM (modo juntos)."""
    fig_hf = go.Figure()
    for r in itens_vis:
        tk_r = r["ticker"]
        mp_r = hf_idx.get(tk_r, {})
        ys_hf = [mp_r.get(p, {}).get(ch_hf_g) for p in ordem_pers_hf]
        v_med_own_g = mp_r.get("MÉDIA", {}).get(ch_hf_g)
        cor_s = cor_por_tk.get(tk_r, "#3b82f6")
        cd_hf = []
        for p, y_v in zip(ordem_pers_hf, ys_hf):
            v_fmt = fmt_cmp_val_fn(y_v, fmt_hf_g)
            if ref_tk and tk_r != ref_tk:
                v_rf = hf_idx.get(ref_tk, {}).get(p, {}).get(ch_hf_g)
                dv_h, c_h, _ = calc_diff_fn(y_v, v_rf, fmt_hf_g, dir_hf_g)
                extra_h = f"<br><span style='color:{c_h}'>vs. {html.escape(ref_tk)}: {html.escape(dv_h)}</span>" if dv_h != "—" else ""
            elif tk_r == ref_tk:
                extra_h = "<br><span style='color:#60a5fa'>🎯 Referência</span>"
            else:
                extra_h = ""
            if p != "MÉDIA":
                dm_txt, cm_txt = fmt_diff_media_fn(y_v, v_med_own_g, fmt_hf_g, dir_hf_g)
                if dm_txt:
                    extra_h += f"<br><span style='color:{cm_txt}'>{html.escape(dm_txt)}</span>"
            cd_hf.append(f"{v_fmt}{extra_h}")
        fig_hf.add_trace(
            go.Bar(
                x=ordem_pers_hf,
                y=[float(v) if ok_cmp_fn(v) else None for v in ys_hf],
                name=tk_r,
                visible=vis_hf_tr,
                marker_color=cor_s,
                customdata=cd_hf,
                hovertemplate=f"<b>{html.escape(tk_r)}</b><br>%{{x}}: <b>%{{customdata}}</b><extra></extra>",
            )
        )
    fig_hf.update_layout(
        height=345,
        barmode="group",
        margin=dict(l=14, r=14, t=38, b=28),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        separators=",.",
        hovermode="x unified",
        yaxis=dict(showgrid=True, gridcolor="rgba(148,163,184,0.14)"),
        xaxis=dict(showgrid=False),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
    )
    return fig_hf