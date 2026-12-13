"""Interface do Estúdio Livre de Gráficos (qualquer tema/assunto, IA + Tampermonkey e manipulação total)."""

from __future__ import annotations

import copy
import html
import json
import math
import time

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from modules.macro_global import (
    ANO_ALVO_MACRO,
    COLUNAS_MACRO,
    _PALETA_ESTUDIO,
    _slug_chave_estudio,
    avaliar_formula_estudio,
    criar_fig_estudio_livre,
    extrair_dataset_macro_para_estudio,
    gerar_prompt_estudio_livre,
    parsear_dados_estudio_livre,
)
from modules.tampermonkey_macro import TAMPERMONKEY_SCRIPT_MACRO

TIPOS_GRAFICO_ESTUDIO = [
    "Barras Verticais",
    "Barras Horizontais",
    "Linhas",
    "Área",
    "Misto (Barras + Linhas)",
    "Dispersão (X vs Y)",
    "Bolhas (X, Y, Tamanho)",
    "Pizza / Rosca",
    "Radar / Teia",
    "Mapa de Calor",
    "Cascata / Ranking (+/-)",
]

ESCALAS_ESTUDIO = [
    "Auto (Painéis por escala)",
    "Eixo duplo (Y1 + Y2)",
    "Grade 2 colunas (1 por indicador)",
    "1 Painel por indicador",
    "Normalizado (0–100%)",
    "Eixo único (Original)",
]

ORDENACOES_ESTUDIO = [
    "Maior primeiro",
    "Menor primeiro",
    "Alfabética",
    "Ordem da tabela",
]

TRANSFORMACOES_ESTUDIO = [
    "Original",
    "% do Total (Participação)",
    "Índice Base 100 (vs 1º item)",
    "Diferença vs Média",
    "Diferença vs Referência",
]


def _dataset_inicial_exemplo() -> dict:
    return {
        "titulo": "Exemplo: Comparativo Econômico Livre",
        "subtitulo": "Edite a tabela abaixo, gere com IA ou puxe do Macro Global",
        "eixo_label": "País",
        "indicadores": [
            {"chave": "carga_trib", "nome": "Carga Tributária", "unidade": "%", "formato": "pct", "casas": 1, "cor": "#38bdf8", "visivel": True, "formato_misto": "Barra", "eixo_y2": False},
            {"chave": "cresc_pib", "nome": "Crescimento PIB", "unidade": "%", "formato": "pct", "casas": 1, "cor": "#22c55e", "visivel": True, "formato_misto": "Linha", "eixo_y2": True},
            {"chave": "pib_pc", "nome": "PIB per Capita", "unidade": "US$", "formato": "usd", "casas": 0, "cor": "#f59e0b", "visivel": True, "formato_misto": "Barra", "eixo_y2": False},
        ],
        "dados": [
            {"item": "Brasil", "grupo": "América Latina", "valores": {"carga_trib": 33.1, "cresc_pib": 2.2, "pib_pc": 10300.0}},
            {"item": "Estados Unidos", "grupo": "América do Norte", "valores": {"carga_trib": 25.2, "cresc_pib": 2.5, "pib_pc": 86600.0}},
            {"item": "Alemanha", "grupo": "Europa", "valores": {"carga_trib": 38.1, "cresc_pib": 0.9, "pib_pc": 54900.0}},
            {"item": "China", "grupo": "Ásia", "valores": {"carga_trib": 21.0, "cresc_pib": 4.6, "pib_pc": 13400.0}},
            {"item": "Chile", "grupo": "América Latina", "valores": {"carga_trib": 20.6, "cresc_pib": 2.4, "pib_pc": 16800.0}},
        ],
    }


def _cfg_padrao(dataset: dict) -> dict:
    inds = dataset.get("indicadores") or []
    ch0 = inds[0]["chave"] if inds else ""
    ch1 = inds[1]["chave"] if len(inds) > 1 else ch0
    ch2 = inds[2]["chave"] if len(inds) > 2 else ""
    return {
        "titulo": dataset.get("titulo") or "Estúdio Livre de Gráficos",
        "subtitulo": dataset.get("subtitulo") or "",
        "tipo": "Barras Verticais",
        "ordenacao": "Maior primeiro",
        "ord_ind": ch0,
        "escala": "Auto (Painéis por escala)",
        "transformacao": "Original",
        "ref_item": "",
        "usar_log": False,
        "mostrar_valores": True,
        "mostrar_legenda": True,
        "top_n": "Todos",
        "linha_ref_modo": "Nenhuma",
        "linha_ref_val": 0.0,
        "altura": 0,
        "ind_x": ch0,
        "ind_y": ch1,
        "ind_tam": ch2 or "Nenhum",
        "grupos_sel": [],
        "itens_sel": [],
    }


def _mesclar_datasets(base: dict, novo: dict) -> dict:
    """Mescla novos indicadores e itens de `novo` sobre `base` preservando o que já existia."""
    out = copy.deepcopy(base)
    chaves_ex = {i["chave"] for i in out.get("indicadores", [])}
    mapa_new_key: dict[str, str] = {}
    for ind in novo.get("indicadores") or []:
        ch_orig = ind["chave"]
        ch_dst = ch_orig if ch_orig not in chaves_ex else _slug_chave_estudio(ch_orig, chaves_ex)
        chaves_ex.add(ch_dst)
        mapa_new_key[ch_orig] = ch_dst
        ind_cp = {**ind, "chave": ch_dst, "cor": _PALETA_ESTUDIO[len(out["indicadores"]) % len(_PALETA_ESTUDIO)]}
        out["indicadores"].append(ind_cp)

    idx_por_nome = {str(r.get("item") or "").strip().lower(): r for r in out.get("dados", [])}
    for r_n in novo.get("dados") or []:
        nm_k = str(r_n.get("item") or "").strip().lower()
        vals_n = {mapa_new_key[k]: v for k, v in (r_n.get("valores") or {}).items() if k in mapa_new_key}
        if nm_k in idx_por_nome:
            idx_por_nome[nm_k].setdefault("valores", {}).update(vals_n)
            if not idx_por_nome[nm_k].get("grupo") and r_n.get("grupo"):
                idx_por_nome[nm_k]["grupo"] = r_n["grupo"]
        else:
            nova_r = {"item": r_n.get("item"), "grupo": r_n.get("grupo") or "", "valores": vals_n}
            out["dados"].append(nova_r)
            idx_por_nome[nm_k] = nova_r
    for r in out["dados"]:
        for ind in out["indicadores"]:
            r.setdefault("valores", {}).setdefault(ind["chave"], None)
    return out


def _aplicar_dataset_no_estado(ds: dict, mesclar: bool = False, prefs: dict | None = None):
    if mesclar and st.session_state.get("mg_est_dataset"):
        ds_final = _mesclar_datasets(st.session_state["mg_est_dataset"], ds)
    else:
        ds_final = ds
    st.session_state["mg_est_dataset"] = ds_final
    cfg = dict(st.session_state.get("mg_est_cfg") or _cfg_padrao(ds_final))
    if not mesclar:
        cfg["titulo"] = ds_final.get("titulo") or cfg["titulo"]
        cfg["subtitulo"] = ds_final.get("subtitulo") or ""
        cfg["grupos_sel"] = []
        cfg["itens_sel"] = []
    if prefs:
        for k in ("tipo", "ordenacao", "escala"):
            if prefs.get(k):
                cfg[k] = prefs[k]
    inds = ds_final.get("indicadores") or []
    chaves_v = {i["chave"] for i in inds}
    if inds and cfg.get("ord_ind") not in chaves_v:
        cfg["ord_ind"] = inds[0]["chave"]
    if inds and cfg.get("ind_x") not in chaves_v:
        cfg["ind_x"] = inds[0]["chave"]
    if inds and cfg.get("ind_y") not in chaves_v:
        cfg["ind_y"] = inds[min(1, len(inds) - 1)]["chave"]
    st.session_state["mg_est_cfg"] = cfg
    st.session_state["mg_est_titulo_inp"] = cfg["titulo"]
    st.session_state["mg_est_sub_inp"] = cfg["subtitulo"]
    st.session_state["mg_est_tipo_v"] = cfg["tipo"]
    st.session_state["mg_est_ord_v"] = cfg["ordenacao"]
    st.session_state["mg_est_escala_v"] = cfg["escala"]
    st.session_state["_mg_est_ed_nonce"] = int(st.session_state.get("_mg_est_ed_nonce", 0)) + 1


def _js_safe(obj) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def render_estudio_livre_tab(
    linhas_todas: list[dict],
    filtradas: list[dict],
    em_brl: bool,
    usd_brl: float,
    brl_ytd: float,
    ler_estudios_fn,
    salvar_estudios_fn,
    on_excluir_estudio_fn,
    gist_ativo: bool,
):
    """Renderiza a aba Estúdio Livre de Gráficos (qualquer tema, IA + Tampermonkey e edição total)."""
    if "mg_est_dataset" not in st.session_state:
        st.session_state["mg_est_dataset"] = _dataset_inicial_exemplo()
    if "mg_est_cfg" not in st.session_state:
        st.session_state["mg_est_cfg"] = _cfg_padrao(st.session_state["mg_est_dataset"])
    if "mg_estudios_salvos" not in st.session_state:
        st.session_state["mg_estudios_salvos"] = ler_estudios_fn() or {}

    dataset = st.session_state["mg_est_dataset"]
    cfg = st.session_state["mg_est_cfg"]

    st.caption(
        "✨ **Estúdio Livre de Gráficos:** crie gráficos sobre **qualquer tema ou assunto** (economia, empresas, países, história, mercado, esportes...), "
        "busque os dados com **IA (Google AI Studio / Tampermonkey)** ou importe CSV/Markdown/Macro Global, e **manipule cada valor, fórmula, filtro, ordem e estilo** ao vivo."
    )

    # 1) CRIAR / BUSCAR DADOS COM IA OU IMPORTAR
    with st.expander("🤖 1. Descrever Gráfico & Buscar Dados com IA (ou Importar)", expanded=True):
        _tema_est = st.text_area(
            "💡 Descreva como você quer o gráfico e o assunto a analisar:",
            placeholder="Ex: Comparar carga tributária (% PIB), IDH, expectativa de vida e PIB per capita nos países da OCDE em 2025/2026\n"
                        "Ou: Evolução da dívida pública do Brasil de 2010 a 2026\n"
                        "Ou: Receita, Lucro Líquido e Margem Líquida das Big Techs (Apple, Microsoft, Nvidia, Alphabet, Amazon)",
            height=72,
            key="mg_est_tema",
        )
        _ce1, _ce2, _ce3 = st.columns([1.9, 1.2, 0.7], vertical_alignment="bottom")
        with _ce1:
            _itens_est = st.text_input(
                "🎯 O que será analisado (itens/eixo principal — opcional):",
                placeholder="Ex: Brasil, EUA, China, Alemanha... ou 2015, 2016... (vazio = IA escolhe)",
                key="mg_est_itens_inp",
            )
        with _ce2:
            _per_est = st.text_input(
                "📅 Período / Escopo:",
                placeholder=f"Ex: {ANO_ALVO_MACRO}, 2010–2026, 3T26...",
                key="mg_est_per_inp",
            )
        with _ce3:
            _qtd_est = st.number_input(
                "🔢 Qtd. itens:",
                min_value=3, max_value=60, value=12, step=1,
                key="mg_est_qtd_sug",
            )

        _ce_i1, _ce_i2 = st.columns([1.8, 1.4], vertical_alignment="bottom")
        with _ce_i1:
            _inds_livres_txt = st.text_input(
                "📏 Indicadores desejados (digite quaisquer métricas separadas por vírgula):",
                placeholder="Ex: Carga Tributária (% PIB), IDH, Salário Médio (US$), Gasto em Educação (%)",
                key="mg_est_inds_inp",
            )
        with _ce_i2:
            _mg_cols_opcs = {c["lbl"].replace("<br>", " "): c["k"] for c in COLUNAS_MACRO if c["k"] not in ("pais", "regime")}
            _mg_cols_add = st.multiselect(
                "➕ Incluir também indicadores do Macro Global (opcional):",
                options=list(_mg_cols_opcs.keys()),
                default=[],
                placeholder="Opcional: selecione se o tema envolver países...",
                key="mg_est_mg_cols_add",
            )

        _cp1, _cp2, _cp3 = st.columns([1.3, 1.1, 1.4], vertical_alignment="bottom")
        with _cp1:
            _pref_tipo = st.selectbox("📊 Tipo de Gráfico inicial:", TIPOS_GRAFICO_ESTUDIO, index=TIPOS_GRAFICO_ESTUDIO.index(cfg.get("tipo", "Barras Verticais")) if cfg.get("tipo") in TIPOS_GRAFICO_ESTUDIO else 0, key="mg_est_pref_tipo")
        with _cp2:
            _pref_ord = st.selectbox("↕️ Ordenação inicial:", ORDENACOES_ESTUDIO, index=ORDENACOES_ESTUDIO.index(cfg.get("ordenacao", "Maior primeiro")) if cfg.get("ordenacao") in ORDENACOES_ESTUDIO else 0, key="mg_est_pref_ord")
        with _cp3:
            _pref_esc = st.selectbox("⚖️ Escala inicial:", ESCALAS_ESTUDIO, index=ESCALAS_ESTUDIO.index(cfg.get("escala", "Auto (Painéis por escala)")) if cfg.get("escala") in ESCALAS_ESTUDIO else 0, key="mg_est_pref_esc")

        _inds_comb = [x.strip() for x in (_inds_livres_txt or "").split(",") if x.strip()]
        for _lb_mg in _mg_cols_add:
            if _lb_mg not in _inds_comb:
                _inds_comb.append(_lb_mg)
        _prompt_est, _ = gerar_prompt_estudio_livre(
            tema=_tema_est,
            o_que_analisar=_itens_est,
            indicadores_txt=", ".join(_inds_comb),
            tipo_grafico=_pref_tipo,
            qtd_itens=int(_qtd_est),
            periodo_ref=_per_est,
        )

        _bridge_est = _js_safe({
            "prompt": _prompt_est,
            "lote_atual": 1,
            "total_lotes": 1,
            "paises_lote": int(_qtd_est),
            "total_paises": int(_qtd_est),
            "tema": (_tema_est or "Estúdio Livre")[:60],
            "load_seq": int(st.session_state.get("_mg_est_load_seq", 0) or 0),
            "concluido": bool(st.session_state.pop("_mg_est_tm_concluido", False)),
            "sig": f"est:{len(_prompt_est)}:{hash(_prompt_est) & 0xFFFFFFFF}",
        })
        _prompt_est_js = _js_safe(_prompt_est)
        components.html(
            f"""<!DOCTYPE html><html><body style="margin:0;padding:0;background:transparent;font-family:system-ui,-apple-system,sans-serif;">
            <script type="application/json" id="mg-estudio-pr-data">{_bridge_est}</script>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
              <a id="lnk-ai-mg-estudio" href="https://aistudio.google.com/prompts/new_chat" target="_blank"
                 style="padding:8px 15px;border-radius:9px;border:1px solid rgba(56,189,248,0.65);background:linear-gradient(135deg,#0284c7,#2563eb);color:#ffffff;font-weight:700;font-size:13px;text-decoration:none;box-shadow:0 2px 10px rgba(37,99,235,0.32);">
                 🌎 Gerar com Google AI Studio ↗</a>
              <button id="btn-cp-est-pr" type="button"
                 style="padding:8px 13px;border-radius:9px;border:1px solid rgba(148,163,184,0.35);background:rgba(15,23,42,0.88);color:#93c5fd;font-weight:600;font-size:12.5px;cursor:pointer;">
                 📋 Copiar Prompt</button>
              <span id="lbl-cp-est-pr" style="font-size:12px;color:#4ade80;font-weight:600;"></span>
            </div>
            <script>(function(){{
              const txt={_prompt_est_js};
              const btn=document.getElementById("btn-cp-est-pr"),lnk=document.getElementById("lnk-ai-mg-estudio"),lbl=document.getElementById("lbl-cp-est-pr");
              async function copiar(){{
                let ok=false;
                try{{if(navigator.clipboard&&navigator.clipboard.writeText){{await navigator.clipboard.writeText(txt);ok=true;}}}}catch(e){{}}
                if(!ok){{try{{const ta=document.createElement("textarea");ta.value=txt;ta.style.position="fixed";ta.style.left="-9999px";document.body.appendChild(ta);ta.select();ok=document.execCommand("copy");document.body.removeChild(ta);}}catch(e){{}}}}
                return ok;
              }}
              if(btn){{btn.addEventListener("click",async function(){{
                const ok=await copiar();
                if(ok){{const t0=btn.textContent;btn.textContent="✓ Prompt copiado!";lbl.textContent="Cole no Google AI Studio";setTimeout(function(){{btn.textContent=t0;}},2600);}}
              }});}}
              if(lnk){{lnk.addEventListener("click",function(){{copiar();}});}}
            }})();</script></body></html>""",
            height=46,
        )

        with st.expander("👁️ Visualizar Prompt / Script Tampermonkey v5.0 (Auto-Sync)", expanded=False):
            st.caption("Para o auto-sync automático funcionar no **Estúdio Livre**, atualize seu script Tampermonkey para a **v5.0** abaixo (o mesmo script funciona tanto no Macro Global quanto aqui).")
            st.code(_prompt_est, language=None)
            st.download_button(
                "⬇️ Baixar Script Tampermonkey v5.0 (.user.js)",
                data=TAMPERMONKEY_SCRIPT_MACRO.encode("utf-8"),
                file_name="painel_b3_macro_autosync_v5.user.js",
                mime="text/javascript",
                key="mg_est_dl_tm",
            )

        if st.session_state.pop("_mg_est_clear_paste", False):
            st.session_state["mg_est_paste_raw"] = ""
        _raw_paste_est = st.text_area(
            "📥 Cole aqui os dados para o Estúdio Livre (JSON da IA, CSV ou tabela Markdown):",
            height=115,
            placeholder="Estúdio Livre: cole aqui o bloco ```json {...} ``` retornado pelo Google AI Studio, ou uma tabela CSV/TSV/Markdown...",
            key="mg_est_paste_raw",
        )

        _ca1, _ca2, _ca3, _ca4 = st.columns([1.4, 1.3, 1.3, 1.0], vertical_alignment="center")
        with _ca1:
            _mesclar_est = st.checkbox(
                "Mesclar como novos indicadores",
                value=False,
                key="mg_est_mesclar_chk",
                help="Marcado: adiciona os novos indicadores aos itens já presentes no Estúdio. Desmarcado: substitui o conjunto atual.",
            )
        with _ca2:
            if st.button("✅ Carregar Dados no Estúdio", type="primary", use_container_width=True, key="mg_est_btn_load", disabled=not bool(_raw_paste_est.strip())):
                _ds_parsed, _err_p = parsear_dados_estudio_livre(_raw_paste_est)
                if _err_p or _ds_parsed is None:
                    st.error(_err_p or "Falha ao ler dados.")
                else:
                    _aplicar_dataset_no_estado(_ds_parsed, mesclar=_mesclar_est, prefs={"tipo": _pref_tipo, "ordenacao": _pref_ord, "escala": _pref_esc})
                    st.session_state["_mg_est_clear_paste"] = True
                    st.session_state["_mg_est_tm_concluido"] = True
                    st.session_state["_mg_est_load_seq"] = int(st.session_state.get("_mg_est_load_seq", 0) or 0) + 1
                    st.session_state["_mg_est_fb"] = f"✅ Dados carregados no Estúdio! ({len(_ds_parsed['dados'])} itens · {len(_ds_parsed['indicadores'])} indicadores)"
                    st.rerun(scope="fragment")
        with _ca3:
            if st.button("📊 Puxar Países do Macro Global", use_container_width=True, key="mg_est_btn_pull_mg", help="Importa os países filtrados da tabela Macro Global + colunas escolhidas acima (ou padrões)."):
                _cols_pull = [_mg_cols_opcs[lb] for lb in _mg_cols_add if lb in _mg_cols_opcs] or ["primario", "nominal", "divida_pib", "juros", "inflacao"]
                _base_pull = filtradas[:40] if filtradas else linhas_todas[:25]
                _ds_mg = extrair_dataset_macro_para_estudio(_base_pull, _cols_pull, em_brl=em_brl, usd_brl=usd_brl, brl_ytd=brl_ytd)
                _aplicar_dataset_no_estado(_ds_mg, mesclar=_mesclar_est, prefs={"tipo": _pref_tipo, "ordenacao": _pref_ord, "escala": _pref_esc})
                st.session_state["_mg_est_fb"] = f"📊 {len(_ds_mg['dados'])} países do Macro Global carregados no Estúdio!"
                st.rerun(scope="fragment")
        with _ca4:
            if st.button("🆕 Tabela Exemplo", use_container_width=True, key="mg_est_btn_reset"):
                _aplicar_dataset_no_estado(_dataset_inicial_exemplo(), mesclar=False)
                st.session_state["_mg_est_fb"] = "🆕 Tabela restaurada para o exemplo editável."
                st.rerun(scope="fragment")

        if st.session_state.get("_mg_est_fb"):
            st.success(st.session_state["_mg_est_fb"])

    # 2) MANIPULAR DADOS, FÓRMULAS E INDICADORES AO VIVO
    with st.expander("🛠️ 2. Manipular Dados, Fórmulas & Indicadores", expanded=False):
        _inds_cur = dataset.get("indicadores") or []
        _rows_cur = dataset.get("dados") or []

        st.caption("✏️ **Edite qualquer célula, nome, grupo ou adicione/exclua linhas direto na tabela (as alterações refletem na hora no gráfico):**")
        _df_cols = ["Item", "Grupo"] + [ind["chave"] for ind in _inds_cur]
        _df_rows = []
        for r in _rows_cur:
            row_d = {"Item": r.get("item") or "", "Grupo": r.get("grupo") or ""}
            vals_r = r.get("valores") or {}
            for ind in _inds_cur:
                v_r = vals_r.get(ind["chave"])
                row_d[ind["chave"]] = float(v_r) if (v_r is not None and isinstance(v_r, (int, float)) and math.isfinite(float(v_r))) else None
            _df_rows.append(row_d)
        _df_base = pd.DataFrame(_df_rows, columns=_df_cols) if _df_rows else pd.DataFrame(columns=_df_cols)

        _col_cfg = {
            "Item": st.column_config.TextColumn(dataset.get("eixo_label") or "Item", required=True),
            "Grupo": st.column_config.TextColumn("Grupo / Categoria"),
        }
        for ind in _inds_cur:
            _col_cfg[ind["chave"]] = st.column_config.NumberColumn(
                f"{ind['nome']}" + (f" ({ind['unidade']})" if ind.get("unidade") else ""),
                format="%.4g",
            )

        _ed_nonce = int(st.session_state.get("_mg_est_ed_nonce", 0))
        _df_edit = st.data_editor(
            _df_base,
            column_config=_col_cfg,
            num_rows="dynamic",
            use_container_width=True,
            hide_index=True,
            key=f"mg_est_editor_{_ed_nonce}",
        )

        # Sincroniza edições da tabela para o dataset em tempo real
        _novos_dados_ed = []
        for _, row_pd in _df_edit.iterrows():
            it_n = str(row_pd.get("Item") or "").strip()
            if not it_n:
                continue
            grp_n = str(row_pd.get("Grupo") or "").strip()
            vals_n = {}
            for ind in _inds_cur:
                raw_v = row_pd.get(ind["chave"])
                vals_n[ind["chave"]] = None if pd.isna(raw_v) else float(raw_v)
            _novos_dados_ed.append({"item": it_n, "grupo": grp_n, "valores": vals_n})
        dataset["dados"] = _novos_dados_ed

        st.markdown("---")
        st.caption(
            "🧮 **Criar novo indicador (manual ou calculado por fórmula):** "
            + ("Chaves disponíveis: " + ", ".join(f"`{i['chave']}`" for i in _inds_cur) if _inds_cur else "Nenhum indicador ainda.")
        )
        _cf1, _cf2, _cf3, _cf4, _cf5 = st.columns([1.4, 0.8, 0.8, 1.8, 1.0], vertical_alignment="bottom")
        with _cf1:
            _f_nome = st.text_input("Nome do novo indicador:", placeholder="Ex: Relação Dívida/Carga", key="mg_est_f_nome")
        with _cf2:
            _f_un = st.text_input("Unidade:", placeholder="%, x, R$", key="mg_est_f_un")
        with _cf3:
            _f_fmt = st.selectbox("Formato:", ["num", "pct", "usd", "brl"], index=0, key="mg_est_f_fmt")
        with _cf4:
            _f_expr = st.text_input("Fórmula (vazio = coluna vazia para editar):", placeholder="Ex: carga_trib / cresc_pib", key="mg_est_f_expr")
        with _cf5:
            if st.button("➕ Criar Indicador", use_container_width=True, key="mg_est_f_add", disabled=not bool(_f_nome.strip())):
                _usadas_f = {i["chave"] for i in _inds_cur}
                _nova_ch = _slug_chave_estudio(_f_nome.strip(), _usadas_f)
                if _f_expr.strip():
                    _vals_calc, _err_f = avaliar_formula_estudio(dataset, _f_expr)
                    if _err_f:
                        st.error(_err_f)
                        _vals_calc = None
                else:
                    _vals_calc = [None] * len(dataset["dados"])
                if _vals_calc is not None:
                    dataset["indicadores"].append({
                        "chave": _nova_ch,
                        "nome": _f_nome.strip(),
                        "unidade": _f_un.strip(),
                        "formato": _f_fmt,
                        "casas": 1 if _f_fmt == "pct" else 2,
                        "cor": _PALETA_ESTUDIO[len(_inds_cur) % len(_PALETA_ESTUDIO)],
                        "visivel": True,
                        "formato_misto": "Barra",
                        "eixo_y2": False,
                    })
                    for idx_r, r in enumerate(dataset["dados"]):
                        r.setdefault("valores", {})[_nova_ch] = _vals_calc[idx_r] if idx_r < len(_vals_calc) else None
                    st.session_state["_mg_est_ed_nonce"] = _ed_nonce + 1
                    st.rerun(scope="fragment")

        if _inds_cur:
            st.markdown("---")
            st.caption("🎨 **Personalizar cada indicador (ordem, nome, cor, visibilidade, Eixo Y2 e formato no Misto):**")
            for idx_i, ind in enumerate(list(_inds_cur)):
                _ch_i = ind["chave"]
                _ci1, _ci2, _ci3, _ci4, _ci5, _ci6, _ci7, _ci8 = st.columns([0.45, 0.75, 1.5, 0.65, 0.75, 0.95, 0.65, 0.45], vertical_alignment="center")
                with _ci1:
                    ind["visivel"] = st.checkbox("Ver", value=bool(ind.get("visivel", True)), key=f"mg_est_vis_{_ch_i}", label_visibility="collapsed", help="Mostrar/ocultar no gráfico")
                with _ci2:
                    _cb1, _cb2 = st.columns(2)
                    with _cb1:
                        if st.button("◀", key=f"mg_est_ml_{_ch_i}_{idx_i}", disabled=(idx_i == 0), help="Mover antes"):
                            _inds_cur[idx_i - 1], _inds_cur[idx_i] = _inds_cur[idx_i], _inds_cur[idx_i - 1]
                            st.rerun(scope="fragment")
                    with _cb2:
                        if st.button("▶", key=f"mg_est_mr_{_ch_i}_{idx_i}", disabled=(idx_i == len(_inds_cur) - 1), help="Mover depois"):
                            _inds_cur[idx_i + 1], _inds_cur[idx_i] = _inds_cur[idx_i], _inds_cur[idx_i + 1]
                            st.rerun(scope="fragment")
                with _ci3:
                    ind["nome"] = st.text_input("Nome", value=ind["nome"], key=f"mg_est_nm_{_ch_i}", label_visibility="collapsed")
                with _ci4:
                    ind["unidade"] = st.text_input("Un.", value=ind.get("unidade", ""), key=f"mg_est_un_{_ch_i}", label_visibility="collapsed", placeholder="Un.")
                with _ci5:
                    ind["formato"] = st.selectbox("Fmt", ["num", "pct", "usd", "brl"], index=["num", "pct", "usd", "brl"].index(ind.get("formato", "num")) if ind.get("formato", "num") in ["num", "pct", "usd", "brl"] else 0, key=f"mg_est_fm_{_ch_i}", label_visibility="collapsed")
                with _ci6:
                    ind["formato_misto"] = st.selectbox("Traço", ["Barra", "Linha", "Área"], index=["Barra", "Linha", "Área"].index(ind.get("formato_misto", "Barra")) if ind.get("formato_misto", "Barra") in ["Barra", "Linha", "Área"] else 0, key=f"mg_est_tr_{_ch_i}", label_visibility="collapsed")
                with _ci7:
                    _cy2_a, _cy2_b = st.columns([1, 1], vertical_alignment="center")
                    with _cy2_a:
                        ind["cor"] = st.color_picker("Cor", value=ind.get("cor", "#38bdf8"), key=f"mg_est_cr_{_ch_i}", label_visibility="collapsed")
                    with _cy2_b:
                        ind["eixo_y2"] = st.checkbox("Y2", value=bool(ind.get("eixo_y2", False)), key=f"mg_est_y2_{_ch_i}", help="Usar eixo direito (Y2) no modo Eixo duplo")
                with _ci8:
                    if st.button("🗑️", key=f"mg_est_del_{_ch_i}_{idx_i}", disabled=(len(_inds_cur) <= 1), help="Remover indicador"):
                        dataset["indicadores"] = [x for x in _inds_cur if x["chave"] != _ch_i]
                        for r in dataset["dados"]:
                            (r.get("valores") or {}).pop(_ch_i, None)
                        st.session_state["_mg_est_ed_nonce"] = _ed_nonce + 1
                        st.rerun(scope="fragment")

    # 3) CONTROLES DE ANÁLISE & VISUALIZAÇÃO
    _inds_vis = [i for i in (dataset.get("indicadores") or []) if i.get("visivel", True)]
    _chaves_vis = [i["chave"] for i in _inds_vis]
    _mapa_vis = {i["chave"]: i["nome"] for i in _inds_vis}
    _grupos_disp = sorted({(r.get("grupo") or "Sem grupo") for r in (dataset.get("dados") or [])})
    _itens_disp = [str(r.get("item") or "") for r in (dataset.get("dados") or []) if str(r.get("item") or "").strip()]

    _ct1, _ct2 = st.columns([1.4, 1.4], vertical_alignment="bottom")
    with _ct1:
        cfg["titulo"] = st.text_input("🏷️ Título do Gráfico:", value=cfg.get("titulo") or dataset.get("titulo") or "", key="mg_est_titulo_inp")
    with _ct2:
        cfg["subtitulo"] = st.text_input("📝 Subtítulo / Fonte:", value=cfg.get("subtitulo") or dataset.get("subtitulo") or "", key="mg_est_sub_inp")

    _cv1, _cv2, _cv3, _cv4 = st.columns([1.3, 1.1, 1.2, 1.4], vertical_alignment="bottom")
    with _cv1:
        cfg["tipo"] = st.selectbox("📊 Tipo de Gráfico:", TIPOS_GRAFICO_ESTUDIO, index=TIPOS_GRAFICO_ESTUDIO.index(cfg.get("tipo", "Barras Verticais")) if cfg.get("tipo") in TIPOS_GRAFICO_ESTUDIO else 0, key="mg_est_tipo_v")
    with _cv2:
        cfg["ordenacao"] = st.selectbox("↕️ Ordenação:", ORDENACOES_ESTUDIO, index=ORDENACOES_ESTUDIO.index(cfg.get("ordenacao", "Maior primeiro")) if cfg.get("ordenacao") in ORDENACOES_ESTUDIO else 0, key="mg_est_ord_v")
    with _cv3:
        if _chaves_vis:
            _idx_oi = _chaves_vis.index(cfg.get("ord_ind")) if cfg.get("ord_ind") in _chaves_vis else 0
            cfg["ord_ind"] = st.selectbox("🎯 Ordenar / Pizza por:", _chaves_vis, index=_idx_oi, format_func=lambda k: _mapa_vis.get(k, k), key="mg_est_ord_ind_v")
    with _cv4:
        cfg["escala"] = st.selectbox("⚖️ Escala / Discrepância:", ESCALAS_ESTUDIO, index=ESCALAS_ESTUDIO.index(cfg.get("escala", "Auto (Painéis por escala)")) if cfg.get("escala") in ESCALAS_ESTUDIO else 0, key="mg_est_escala_v")

    _ca_1, _ca_2, _ca_3, _ca_4 = st.columns([1.3, 1.1, 0.9, 1.3], vertical_alignment="bottom")
    with _ca_1:
        cfg["transformacao"] = st.selectbox("🔄 Transformação Analítica:", TRANSFORMACOES_ESTUDIO, index=TRANSFORMACOES_ESTUDIO.index(cfg.get("transformacao", "Original")) if cfg.get("transformacao") in TRANSFORMACOES_ESTUDIO else 0, key="mg_est_transf_v")
    with _ca_2:
        if cfg["transformacao"] == "Diferença vs Referência" and _itens_disp:
            _idx_rf = _itens_disp.index(cfg.get("ref_item")) if cfg.get("ref_item") in _itens_disp else 0
            cfg["ref_item"] = st.selectbox("📌 Item referência:", _itens_disp, index=_idx_rf, key="mg_est_ref_it_v")
        else:
            _top_opcs = ["Todos", 5, 10, 15, 25, 40]
            _idx_tn = _top_opcs.index(cfg.get("top_n", "Todos")) if cfg.get("top_n", "Todos") in _top_opcs else 0
            cfg["top_n"] = st.selectbox("🔢 Exibir Top N:", _top_opcs, index=_idx_tn, key="mg_est_topn_v")
    with _ca_3:
        cfg["linha_ref_modo"] = st.selectbox("📏 Linha Ref.:", ["Nenhuma", "Média", "Mediana", "Valor manual"], index=["Nenhuma", "Média", "Mediana", "Valor manual"].index(cfg.get("linha_ref_modo", "Nenhuma")) if cfg.get("linha_ref_modo", "Nenhuma") in ["Nenhuma", "Média", "Mediana", "Valor manual"] else 0, key="mg_est_lref_v")
    with _ca_4:
        if cfg["linha_ref_modo"] == "Valor manual":
            cfg["linha_ref_val"] = st.number_input("Valor da linha:", value=float(cfg.get("linha_ref_val") or 0.0), key="mg_est_lref_val_v")
        else:
            _ch_1, _ch_2, _ch_3 = st.columns(3)
            with _ch_1:
                cfg["mostrar_valores"] = st.checkbox("Valores", value=bool(cfg.get("mostrar_valores", True)), key="mg_est_vals_v")
            with _ch_2:
                cfg["usar_log"] = st.checkbox("Log", value=bool(cfg.get("usar_log", False)), key="mg_est_log_v")
            with _ch_3:
                cfg["mostrar_legenda"] = st.checkbox("Legenda", value=bool(cfg.get("mostrar_legenda", True)), key="mg_est_leg_v")

    if cfg["tipo"] in ("Dispersão (X vs Y)", "Bolhas (X, Y, Tamanho)") and _chaves_vis:
        _dx1, _dx2, _dx3 = st.columns(3, vertical_alignment="bottom")
        with _dx1:
            cfg["ind_x"] = st.selectbox("Eixo X:", _chaves_vis, index=_chaves_vis.index(cfg.get("ind_x")) if cfg.get("ind_x") in _chaves_vis else 0, format_func=lambda k: _mapa_vis.get(k, k), key="mg_est_ix_v")
        with _dx2:
            cfg["ind_y"] = st.selectbox("Eixo Y:", _chaves_vis, index=_chaves_vis.index(cfg.get("ind_y")) if cfg.get("ind_y") in _chaves_vis else min(1, len(_chaves_vis) - 1), format_func=lambda k: _mapa_vis.get(k, k), key="mg_est_iy_v")
        with _dx3:
            _op_tam = ["Nenhum"] + _chaves_vis
            cfg["ind_tam"] = st.selectbox("Tamanho da bolha:", _op_tam, index=_op_tam.index(cfg.get("ind_tam")) if cfg.get("ind_tam") in _op_tam else 0, format_func=lambda k: "Fixo" if k == "Nenhum" else _mapa_vis.get(k, k), key="mg_est_itam_v", disabled=(cfg["tipo"] != "Bolhas (X, Y, Tamanho)"))

    _cf_1, _cf_2, _cf_3 = st.columns([1.4, 2.0, 0.8], vertical_alignment="bottom")
    with _cf_1:
        if len(_grupos_disp) > 1:
            cfg["grupos_sel"] = st.multiselect("🧩 Filtrar Grupos:", _grupos_disp, default=[g for g in (cfg.get("grupos_sel") or []) if g in _grupos_disp], placeholder="Todos os grupos", key="mg_est_f_grp")
        else:
            cfg["grupos_sel"] = []
    with _cf_2:
        cfg["itens_sel"] = st.multiselect("🔎 Filtrar Itens específicos:", _itens_disp, default=[it for it in (cfg.get("itens_sel") or []) if it in _itens_disp], placeholder="Todos os itens", key="mg_est_f_it")
    with _cf_3:
        cfg["altura"] = st.number_input("📐 Altura (0=auto):", min_value=0, max_value=1800, value=int(cfg.get("altura") or 0), step=40, key="mg_est_alt_v")

    _fig_est = criar_fig_estudio_livre(dataset, cfg)
    _chart_sig_est = f"mg_est_plt_{cfg['tipo']}_{cfg['escala']}_{cfg['transformacao']}_{int(cfg['usar_log'])}_{int(cfg['mostrar_valores'])}_{len(_inds_vis)}"
    st.plotly_chart(_fig_est, use_container_width=True, key=_chart_sig_est)

    # 4) SALVAR / CARREGAR / EXPORTAR ESTÚDIO COMPLETO
    _est_salvos = st.session_state["mg_estudios_salvos"]
    _cs1, _cs2, _cs3, _cs4, _cs5, _cs6 = st.columns([1.5, 1.0, 1.3, 0.85, 0.85, 0.85], vertical_alignment="bottom")
    with _cs1:
        _nm_sv = st.text_input("💾 Salvar Estúdio (dados + gráfico):", placeholder="Ex: Carga Tributária OCDE", key="mg_est_sv_nome")
    with _cs2:
        if st.button("💾 Salvar", type="primary", use_container_width=True, key="mg_est_sv_btn", disabled=not bool(_nm_sv.strip())):
            _est_salvos[_nm_sv.strip()] = {
                "dataset": copy.deepcopy(dataset),
                "cfg": copy.deepcopy(cfg),
                "salvo_em": int(time.time()),
            }
            st.session_state["mg_estudios_salvos"] = _est_salvos
            _dest = salvar_estudios_fn(_est_salvos)
            _onde = "nuvem (Gist) e local" if (_dest == "nuvem" or gist_ativo) else "armazenamento local"
            st.success(f"Estúdio **'{_nm_sv.strip()}'** salvo ({_onde})!")
            st.rerun(scope="fragment")
    with _cs3:
        _op_sv = ["Nenhum"] + list(_est_salvos.keys())
        _sel_sv = st.selectbox("📂 Estúdios Salvos:", _op_sv, index=_op_sv.index(st.session_state.get("_mg_est_carregado", "Nenhum")) if st.session_state.get("_mg_est_carregado") in _op_sv else 0, key="mg_est_sel_sv")
        if _sel_sv != "Nenhum" and st.session_state.get("_mg_est_carregado") != _sel_sv:
            _pac_sv = _est_salvos[_sel_sv]
            st.session_state["mg_est_dataset"] = copy.deepcopy(_pac_sv["dataset"])
            st.session_state["mg_est_cfg"] = copy.deepcopy(_pac_sv["cfg"])
            st.session_state["_mg_est_carregado"] = _sel_sv
            st.session_state["_mg_est_ed_nonce"] = int(st.session_state.get("_mg_est_ed_nonce", 0)) + 1
            st.rerun(scope="fragment")
    with _cs4:
        if st.button("🗑️ Deletar", use_container_width=True, key="mg_est_del_sv", disabled=(_sel_sv == "Nenhum")):
            on_excluir_estudio_fn(_sel_sv)
    with _cs5:
        _csv_est = _df_edit.rename(columns={i["chave"]: i["nome"] for i in _inds_cur}).to_csv(index=False, sep=";").encode("utf-8-sig")
        st.download_button("⬇️ CSV", data=_csv_est, file_name="estudio_livre.csv", mime="text/csv", use_container_width=True, key="mg_est_dl_csv")
    with _cs6:
        _json_est = json.dumps(dataset, ensure_ascii=False, indent=2).encode("utf-8")
        st.download_button("⬇️ JSON", data=_json_est, file_name="estudio_livre.json", mime="application/json", use_container_width=True, key="mg_est_dl_json")