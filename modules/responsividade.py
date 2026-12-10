"""Camada centralizada de responsividade (desktop, tablet, celular e touch).

Para ajustar ou corrigir a responsividade de qualquer parte do painel,
edite apenas este módulo. As regras principais usam `html body:not(#_r)`
para sobrescrever estilos inline ou blocos CSS específicos de cada aba.
"""

import re
import streamlit as st


def _compactar_css(css: str) -> str:
    """Remove comentários e quebras de linha para evitar conflito com o Markdown."""
    sem_comentarios = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return " ".join(ln.strip() for ln in sem_comentarios.splitlines() if ln.strip())


def construir_style_responsivo(css_regras: str, host_class: str | None = "rsp-css-host") -> str:
    """Empacota regras CSS em <style>, opcionalmente com host oculto para Streamlit."""
    corpo = _compactar_css(css_regras)
    if not host_class:
        return f"<style>{corpo}</style>"
    return (
        f"<span class='{host_class}' style='display:none;'></span>"
        f"<style>{corpo}</style>"
    )


# ---------------------------------------------------------------------------
# 1. REGRAS GLOBAIS (todas as larguras de tela)
# ---------------------------------------------------------------------------
_CSS_BASE = """
div[data-testid='stElementContainer']:has(.rsp-css-host),
div.element-container:has(.rsp-css-host) {
    display:none!important;margin:0!important;padding:0!important;height:0!important;
}
html body:not(#_r) [data-testid='stMainBlockContainer'] {
    max-width:100%!important;box-sizing:border-box!important;
    padding-bottom:calc(4rem + env(safe-area-inset-bottom,0px))!important;
}
html body:not(#_r) [data-testid='stMarkdownContainer'] img,
html body:not(#_r) [data-testid='stImage'] img,
html body:not(#_r) video {
    max-width:100%!important;
}
html body:not(#_r) [data-testid='stPlotlyChart'],
html body:not(#_r) [data-testid='stDataFrame'],
html body:not(#_r) [data-testid='stIFrame'],
html body:not(#_r) iframe {
    max-width:100%!important;
}
html body:not(#_r) [data-testid='stMarkdownContainer'] p,
html body:not(#_r) [data-testid='stMarkdownContainer'] li {
    overflow-wrap:break-word;
}
html body:not(#_r) pre {
    max-width:100%;overflow-x:auto;
}
html body:not(#_r) details.cart-sec-card>summary.cart-sec-summary,
html body:not(#_r) details.nw-asset-card>summary.nw-asset-summary {
    flex-wrap:wrap!important;
}
html body:not(#_r) [data-testid='stPopoverBody'] {
    max-width:calc(100vw - 1.5rem)!important;min-width:0!important;
}
html body:not(#_r) [data-testid='stDialog'] div[role='dialog'] {
    max-width:96vw!important;
}
html body:not(#_r) .col-vis-menu-portal {
    max-width:calc(100vw - 16px)!important;
    min-width:min(260px,calc(100vw - 16px))!important;
}
"""


# ---------------------------------------------------------------------------
# 2. BREAKPOINTS DE DESKTOP MÉDIO E TABLET (1760px -> 900px)
# ---------------------------------------------------------------------------
_CSS_DESKTOP_TABLET = """
@media(max-width:1760px) {
    html body:not(#_r) .cart-sec-summary:has(.cart-sec-mid) {flex-wrap:wrap;}
}
@media(max-width:1280px) {
    html body:not(#_r) .nw-row {
        grid-template-columns:minmax(110px,160px) minmax(0,1fr) minmax(90px,150px) minmax(80px,130px) 22px!important;
        gap:8px!important;
    }
}
@media(max-width:1180px) {
    html body:not(#_r) [data-testid='stHorizontalBlock']:has(.cdb-one-line-host)>[data-testid='stColumn'] {
        flex:1 1 min(100%,150px)!important;min-width:min(100%,150px)!important;width:auto!important;
    }
}
@media(max-width:1100px) {
    html body:not(#_r) [data-testid='stMainBlockContainer'] {
        padding-left:1.5rem!important;padding-right:1.5rem!important;
    }
    html body:not(#_r) [data-testid='stHorizontalBlock']:has(>[data-testid='stColumn']:nth-child(4)):not(:has(.cart-top-bar-host,.cdb-one-line-host,.cart-rx-hdr-host)) {
        flex-wrap:wrap!important;
    }
    html body:not(#_r) [data-testid='stHorizontalBlock']:has(>[data-testid='stColumn']:nth-child(4)):not(:has(.cart-top-bar-host,.cdb-one-line-host,.cart-rx-hdr-host))>[data-testid='stColumn'] {
        flex:1 1 min(100%,220px)!important;min-width:min(100%,220px)!important;width:auto!important;
    }
}
@media(max-width:1050px) {
    html body:not(#_r) .cart-sec-mid>div {
        white-space:normal!important;overflow:visible!important;
    }
    html body:not(#_r) .cart-sec-mid>div:is([style*='display:flex'],[style*='display: flex']) {
        flex-wrap:wrap!important;gap:8px 14px!important;
    }
}
@media(max-width:1000px) {
    html body:not(#_r) .pc-cards {grid-template-columns:repeat(2,minmax(0,1fr));}
}
@media(max-width:960px) {
    html body:not(#_r) div[data-testid='stHorizontalBlock']:has(.cart-top-bar-host) {
        flex-wrap:wrap!important;
    }
}
@media(max-width:900px) {
    html body:not(#_r) [data-testid='stHorizontalBlock']:has(>[data-testid='stColumn']:nth-child(3)):not(:has(.cart-top-bar-host,.cdb-one-line-host,.cart-rx-hdr-host)) {
        flex-wrap:wrap!important;
    }
    html body:not(#_r) [data-testid='stHorizontalBlock']:has(>[data-testid='stColumn']:nth-child(3)):not(:has(.cart-top-bar-host,.cdb-one-line-host,.cart-rx-hdr-host))>[data-testid='stColumn'] {
        flex:1 1 min(100%,200px)!important;min-width:min(100%,200px)!important;width:auto!important;
    }
    html body:not(#_r) details.cart-sec-card>summary.cart-sec-summary .cart-sec-right {
        margin-left:0!important;gap:14px!important;
    }
    html body:not(#_r) [data-testid='stTabs'] [role='tablist'] [role='tab'] {
        padding:9px 14px!important;
    }
    html body:not(#_r) .nw-row {
        grid-template-columns:1fr!important;gap:6px!important;padding:11px 14px!important;
    }
}
"""


# ---------------------------------------------------------------------------
# 3. TABELAS, COLUNAS STICKY E GRÁFICOS SVG EM TELAS <= 820px
# ---------------------------------------------------------------------------
_CSS_TABELAS_820 = """
@media(max-width:820px) {
    html body:not(#_r) .val-table-wrap,
    html body:not(#_r) .cart-wrap,
    html body:not(#_r) .hist-wrap,
    html body:not(#_r) .prov-tbl-wrap {
        max-width:100%!important;-webkit-overflow-scrolling:touch;overscroll-behavior-x:contain;
    }
    html body:not(#_r) .val-table td,
    html body:not(#_r) .val-table th,
    html body:not(#_r) .cart-table td {
        font-size:12px!important;
    }
    html body:not(#_r) .cart-sec-mid {
        width:100%!important;max-width:100%!important;box-sizing:border-box!important;margin:0!important;
    }
    html body:not(#_r) .cart-sec-mid>div {
        white-space:normal!important;overflow:visible!important;text-overflow:clip!important;
    }
    html body:not(#_r) .cart-sec-mid>div:is([style*='display:flex'],[style*='display: flex']) {
        flex-wrap:wrap!important;
    }
    html body:not(#_r) .cart-sec-mid>div:is([style*='display:flex'],[style*='display: flex'])>div {
        flex:1 1 200px!important;min-width:0!important;
    }
    html body:not(#_r) .cart-sec-mid>div:is([style*='display:flex'],[style*='display: flex'])>div+div {
        border-left:none!important;padding-left:0!important;
    }
    html body:not(#_r) .cart-sec-summary:has(.cart-sec-mid) {
        flex-wrap:wrap!important;
    }
    html body:not(#_r) .cart-table td:first-child,
    html body:not(#_r) .hist-table td:first-child,
    html body:not(#_r) .prov-tbl td:first-child {
        position:sticky!important;left:0!important;z-index:6!important;
        background-color:var(--val-sticky-bg,#0e1117)!important;background-clip:padding-box!important;
        box-shadow:2px 0 6px rgba(0,0,0,0.35)!important;
    }
    html body:not(#_r) .cart-table th:first-child,
    html body:not(#_r) .hist-table th:first-child,
    html body:not(#_r) .prov-tbl th:first-child {
        position:sticky!important;left:0!important;z-index:8!important;
        background-color:var(--val-sticky-bg,#0e1117)!important;
        background-image:linear-gradient(rgba(128,128,128,0.16),rgba(128,128,128,0.16))!important;
        background-clip:padding-box!important;box-shadow:2px 0 6px rgba(0,0,0,0.35)!important;
    }
    html body:not(#_r) .val-table th.col-sticky-0,
    html body:not(#_r) .val-table th.col-sticky-1 {
        position:sticky!important;z-index:25!important;
        background-color:var(--val-sticky-bg,#0e1117)!important;
        background-image:linear-gradient(rgba(128,128,128,0.16),rgba(128,128,128,0.16))!important;
    }
    html body:not(#_r) .val-table td.col-sticky-0,
    html body:not(#_r) .val-table td.col-sticky-1 {
        position:sticky!important;z-index:15!important;
        background-color:var(--val-sticky-bg,#0e1117)!important;
    }
    html body:not(#_r) .val-table .col-sticky-0 {left:0!important;}
    html body:not(#_r) .val-table:has(.col-sticky-1) th.col-sticky-0,
    html body:not(#_r) .val-table:has(.col-sticky-1) td.col-sticky-0,
    html body:not(#_r) .val-table:has(.col-sticky-1) colgroup col:nth-child(1) {
        width:42px!important;min-width:42px!important;max-width:42px!important;box-sizing:border-box!important;
    }
    html body:not(#_r) .val-table:has(.col-sticky-1) th.col-sticky-1,
    html body:not(#_r) .val-table:has(.col-sticky-1) td.col-sticky-1,
    html body:not(#_r) .val-table:has(.col-sticky-1) colgroup col:nth-child(2) {
        width:80px!important;min-width:80px!important;max-width:80px!important;box-sizing:border-box!important;
    }
    html body:not(#_r) .val-table th.col-sticky-1,
    html body:not(#_r) .val-table td.col-sticky-1 {
        left:42px!important;padding-left:6px!important;padding-right:6px!important;
    }
    html body:not(#_r) .val-table td.col-sticky-1>div>div>:not(.ticker-badges-row) {
        display:none!important;
    }
    html body:not(#_r) .val-table td.col-sticky-1>div {
        flex-direction:column!important;align-items:center!important;justify-content:center!important;gap:3px!important;
    }
    html body:not(#_r) .val-table td.col-sticky-1>div>div {
        width:100%!important;text-align:center!important;
    }
    html body:not(#_r) .val-table td.col-sticky-1 .ticker-badges-row {
        justify-content:center!important;gap:3px!important;
    }
    html body:not(#_r) .val-table th.col-sticky-1 {
        padding-right:22px!important;font-size:11px!important;white-space:normal!important;
    }
    html body:not(#_r) .val-table th.col-sticky-1 .th-col-actions {right:3px!important;}
    html body:not(#_r) .cart-table:has(td:first-child>div:is([style*='display:flex'],[style*='display: flex'])) th:first-child,
    html body:not(#_r) .cart-table:has(td:first-child>div:is([style*='display:flex'],[style*='display: flex'])) td:first-child,
    html body:not(#_r) .cart-table:has(td:first-child>div:is([style*='display:flex'],[style*='display: flex'])) colgroup col:first-child {
        width:84px!important;min-width:84px!important;max-width:84px!important;box-sizing:border-box!important;
    }
    html body:not(#_r) .cart-table td:first-child>div>div>br,
    html body:not(#_r) .cart-table td:first-child>div>div>small {
        display:none!important;
    }
    html body:not(#_r) .cart-table td:first-child>div:is([style*='display:flex'],[style*='display: flex']):has(>span:first-child>img) {
        flex-direction:column!important;align-items:center!important;justify-content:center!important;gap:3px!important;
    }
    html body:not(#_r) .cart-table td:first-child>div:is([style*='display:flex'],[style*='display: flex']):has(>span:first-child>img)>div {
        width:100%!important;text-align:center!important;
    }
    html body:not(#_r) .cart-table:has(td:first-child>div:is([style*='display:flex'],[style*='display: flex'])) th:first-child {
        padding-right:22px!important;padding-left:6px!important;font-size:11px!important;white-space:normal!important;
    }
    html body:not(#_r) .cart-table:has(td:first-child>div:is([style*='display:flex'],[style*='display: flex'])) th:first-child .th-col-actions {
        right:3px!important;
    }
    html body:not(#_r) .cart-table td:first-child {
        padding-left:8px!important;padding-right:6px!important;
    }
    html body:not(#_r) .val-table,
    html body:not(#_r) .cart-table,
    html body:not(#_r) .hist-table,
    html body:not(#_r) .prov-tbl {
        width:auto!important;min-width:100%!important;
    }
    html body:not(#_r) [data-testid='stMarkdownContainer'] table:not([class]) {
        display:block!important;max-width:100%!important;overflow-x:auto!important;-webkit-overflow-scrolling:touch;
    }
    html body:not(#_r) [data-testid='stMarkdownContainer'] table:not([class]) td:first-child,
    html body:not(#_r) [data-testid='stMarkdownContainer'] table:not([class]) th:first-child {
        position:sticky!important;left:0!important;z-index:4!important;background-color:var(--val-sticky-bg,#0e1117)!important;
    }
    html body:not(#_r) [data-testid='stMarkdownContainer']:has(svg.pc-chart) {
        overflow-x:auto!important;overflow-y:hidden!important;-webkit-overflow-scrolling:touch;
    }
    html body:not(#_r) svg.pc-chart {
        min-width:680px!important;width:680px!important;max-width:none!important;
    }
}
"""


# ---------------------------------------------------------------------------
# 4. CELULAR (<= 640px, <= 560px, <= 480px) E TOUCH (pointer: coarse)
# ---------------------------------------------------------------------------
_CSS_MOBILE_TOUCH = """
@media(max-width:640px) {
    html body:not(#_r) [data-testid='stMainBlockContainer'] {
        padding-left:.75rem!important;padding-right:.75rem!important;padding-top:3.5rem!important;
    }
    html body:not(#_r) [data-testid='stHorizontalBlock']:not(:has(.cart-top-bar-host,.cdb-one-line-host,.cart-rx-hdr-host)) {
        flex-wrap:wrap!important;row-gap:.6rem!important;
    }
    html body:not(#_r) [data-testid='stHorizontalBlock']:not(:has(.cart-top-bar-host,.cdb-one-line-host,.cart-rx-hdr-host))>[data-testid='stColumn'] {
        flex:1 1 100%!important;min-width:100%!important;width:100%!important;
    }
    html body:not(#_r) [data-testid='stHorizontalBlock']:has(.cart-rx-hdr-host) {
        flex-wrap:wrap!important;padding:8px 10px!important;
    }
    html body:not(#_r) [data-testid='stHorizontalBlock']:has(.cart-rx-hdr-host)>[data-testid='stColumn'] {
        flex:1 1 auto!important;min-width:0!important;width:auto!important;
    }
    html body:not(#_r) [data-testid='stHorizontalBlock']:has(.cart-top-bar-host) {
        padding:10px 12px!important;
    }
    html body:not(#_r) [data-testid='stTabs'] [role='tablist'] {gap:6px!important;}
    html body:not(#_r) [data-testid='stTabs'] [role='tablist'] [role='tab'] {
        padding:7px 10px!important;min-height:40px!important;
    }
    html body:not(#_r) [data-testid='stTabs'] [role='tablist'] [role='tab'] p {
        font-size:13px!important;gap:5px!important;
    }
    html body:not(#_r) h1,html body:not(#_r) [data-testid='stHeading'] h1 {font-size:1.6rem!important;line-height:1.25!important;}
    html body:not(#_r) h2,html body:not(#_r) [data-testid='stHeading'] h2 {font-size:1.35rem!important;line-height:1.25!important;}
    html body:not(#_r) h3,html body:not(#_r) [data-testid='stHeading'] h3 {font-size:1.15rem!important;line-height:1.3!important;}
    html body:not(#_r) [data-testid='stMetricValue'] {font-size:1.5rem!important;}
    html body:not(#_r) input,html body:not(#_r) textarea,html body:not(#_r) [data-baseweb='select'] input {
        font-size:16px!important;
    }
    html body:not(#_r) div[data-testid='stExpander'] div[data-testid='stExpanderDetails'] {
        padding:12px 12px 18px 12px!important;
    }
    html body:not(#_r) section[data-testid='stSidebar'][aria-expanded='true'] {
        min-width:0!important;max-width:92vw!important;
    }
    html body:not(#_r) .col-vis-menu-portal {
        left:8px!important;right:8px!important;width:auto!important;max-width:none!important;
    }
    html body:not(#_r) :is([style*='repeat(4,minmax(0,1fr))'],[style*='repeat(4, minmax(0, 1fr))']) {
        grid-template-columns:repeat(2,minmax(0,1fr))!important;
    }
    html body:not(#_r) [style*='minmax(340px'],
    html body:not(#_r) [style*='minmax(320px'],
    html body:not(#_r) [style*='minmax(290px'],
    html body:not(#_r) [style*='minmax(260px'],
    html body:not(#_r) [style*='minmax(240px'],
    html body:not(#_r) [style*='minmax(230px'] {
        grid-template-columns:minmax(0,1fr)!important;
    }
    html body:not(#_r) [style*='minmax(220px'],
    html body:not(#_r) [style*='minmax(215px'],
    html body:not(#_r) [style*='minmax(210px'],
    html body:not(#_r) [style*='minmax(200px'],
    html body:not(#_r) .prov-kpi-grid,
    html body:not(#_r) .prov-m-kpis {
        grid-template-columns:repeat(auto-fit,minmax(min(100%,150px),1fr))!important;
    }
    html body:not(#_r) .pc-rosca {gap:18px!important;min-height:0!important;}
    html body:not(#_r) .pc-rosca-leg {min-width:0!important;}
    html body:not(#_r) .pc-legenda {flex-wrap:wrap!important;gap:8px 14px!important;}
    html body:not(#_r) details.cart-sec-card>summary.cart-sec-summary,
    html body:not(#_r) details.nw-asset-card>summary.nw-asset-summary {
        padding:10px 12px!important;gap:8px!important;
    }
    html body:not(#_r) .cart-sec-cmp {border-left:none!important;padding-left:0!important;margin-left:0!important;}
    html body:not(#_r) .cart-sec-right {gap:12px!important;width:100%;}
    html body:not(#_r) .cart-sec-mid {margin:0!important;width:100%;}
    html body:not(#_r) [data-testid='stTabs']:not([role='tabpanel'] * ) [role='tablist']:not([role='tabpanel'] * ) {
        flex-wrap:nowrap!important;overflow-x:auto!important;overflow-y:hidden!important;
        -webkit-overflow-scrolling:touch;scrollbar-width:none;padding:6px 4px 12px 4px!important;
    }
    html body:not(#_r) [data-testid='stTabs']:not([role='tabpanel'] * ) [role='tablist']:not([role='tabpanel'] * )::-webkit-scrollbar {
        display:none!important;
    }
    html body:not(#_r) [data-testid='stTabs']:not([role='tabpanel'] * ) [role='tablist']:not([role='tabpanel'] * ) [role='tab'] {
        flex:0 0 auto!important;white-space:nowrap!important;
    }
    html body:not(#_r) [data-b3-fixa='1'] {padding-top:2px!important;padding-bottom:2px!important;}
    html body:not(#_r) [data-testid='stPlotlyChart'] {
        overflow-x:auto!important;overflow-y:hidden!important;-webkit-overflow-scrolling:touch;
    }
    html body:not(#_r) [data-testid='stPlotlyChart'] .js-plotly-plot {min-width:520px;}
    html body:not(#_r) [data-testid='stPlotlyChart'] .modebar-container {display:none!important;}
}
@media(max-width:560px) {
    html body:not(#_r) .pc-cards {grid-template-columns:1fr;}
}
@media(max-width:480px) {
    html body:not(#_r) .ibov-cards-bot {grid-template-columns:repeat(auto-fit,minmax(min(100%,130px),1fr))!important;}
    html body:not(#_r) .pc-val {font-size:15px!important;}
    html body:not(#_r) [data-testid='stMainBlockContainer'] {padding-left:.5rem!important;padding-right:.5rem!important;}
}
@media(pointer:coarse) {
    html body:not(#_r) [data-testid='stButton'] button,
    html body:not(#_r) [data-testid='stDownloadButton'] button,
    html body:not(#_r) [data-testid='stFormSubmitButton'] button,
    html body:not(#_r) [data-testid='stPopover'] button {
        min-height:44px!important;
    }
    html body:not(#_r) [data-testid='stCheckbox'] label,
    html body:not(#_r) [data-testid='stRadio'] label {
        min-height:36px;
    }
}
"""


# ---------------------------------------------------------------------------
# 5. REGRAS RESPONSIVAS PARA O IFRAME DA FAIXA MACRO (carteira)
# ---------------------------------------------------------------------------
_CSS_IFRAME_MACRO = """
@media(max-width:1000px) {
    .pc-cards {grid-template-columns:repeat(2,minmax(0,1fr));}
}
@media(max-width:560px) {
    .pc-cards {grid-template-columns:1fr;}
}
@media(max-width:480px) {
    .pc-val {font-size:15px!important;}
}
"""


CSS_RESPONSIVO = construir_style_responsivo(
    _CSS_BASE + _CSS_DESKTOP_TABLET + _CSS_TABELAS_820 + _CSS_MOBILE_TOUCH,
    host_class="rsp-css-host",
)

CSS_RESPONSIVO_IFRAME = construir_style_responsivo(
    _CSS_IFRAME_MACRO,
    host_class=None,
)


def aplicar_css_responsivo() -> None:
    """Injeta a camada responsiva global no app Streamlit."""
    st.markdown(CSS_RESPONSIVO, unsafe_allow_html=True)