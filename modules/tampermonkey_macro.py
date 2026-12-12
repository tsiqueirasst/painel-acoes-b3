"""Script Tampermonkey embutido para automação Macro Global via Google AI Studio."""

_TM_PART_1 = r"""// ==UserScript==
// @name         Painel B3 ➔ Google AI Studio Macro Auto-Sync
// @namespace    https://github.com/tsiqueirasst/painel-acoes-b3
// @version      4.9
// @description  Automação contínua em lotes com HUD arrastável, posições independentes por site, captura completa sem corte no streaming e clique garantido em Aplicar na Tabela
// @author       Painel B3
// @match        https://*.streamlit.app/*
// @match        http://localhost:*/*
// @match        http://127.0.0.1:*/*
// @match        https://aistudio.google.com/*
// @noframes
// @grant        GM_setValue
// @grant        GM_getValue
// @grant        GM_deleteValue
// @grant        GM_addValueChangeListener
// @run-at       document-idle
// ==/UserScript==

(function () {
    'use strict';

    const IS_AI_STUDIO = window.location.hostname === "aistudio.google.com";
    const TAB_ID = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const TAB_LOAD_TS = Date.now();
    const NAV_ENTRY = (typeof performance !== "undefined" && performance.getEntriesByType)
        ? performance.getEntriesByType("navigation")[0]
        : null;
    const EH_RELOAD = NAV_ENTRY ? NAV_ENTRY.type === "reload" : false;

    const ICONE_HUD = "🌎";
    const POS_KEY = IS_AI_STUDIO ? "tm_hud_pos_aistudio" : "tm_hud_pos_painel";
    const MIN_KEY = IS_AI_STUDIO ? "tm_hud_min_aistudio" : "tm_hud_min_painel";

    const HIERARQUIA_MODELOS_GRATIS = [
        "gemini 4 hydrogen",
        "gemini-4-hydrogen",
        "gemini 3.5 flash lite",
        "gemini-3.5-flash-lite",
        "gemini 3.5 flash",
        "gemini-3.5-flash",
        "gemini 2.5 flash",
        "gemini-2.5-flash",
        "gemini 2.0 flash",
        "gemini-2.0-flash"
    ];

    function estaVisivel() {
        return Boolean(GM_getValue("tm_hud_visivel", false));
    }

    function estaMinimizado() {
        return Boolean(GM_getValue(MIN_KEY, false));
    }

    function estaPausado() {
        return Boolean(GM_getValue("tm_pausado", false));
    }

    function getPosicaoSalva() {
        return GM_getValue(POS_KEY, null);
    }

    function salvarPosicao(left, top) {
        GM_setValue(POS_KEY, { left: Math.round(left), top: Math.round(top) });
    }

    function aplicarPosicaoElemento(el) {
        if (!el) return;
        const pos = getPosicaoSalva();
        const rect = el.getBoundingClientRect();
        const w = rect.width || (estaMinimizado() ? 54 : 365);
        const h = rect.height || (estaMinimizado() ? 54 : 130);
        const maxL = Math.max(8, window.innerWidth - w - 8);
        const maxT = Math.max(8, window.innerHeight - h - 8);

        if (pos && typeof pos.left === "number" && typeof pos.top === "number") {
            const l = Math.max(8, Math.min(maxL, pos.left));
            const t = Math.max(8, Math.min(maxT, pos.top));
            el.style.left = `${l}px`;
            el.style.top = `${t}px`;
            el.style.right = "auto";
        } else {
            el.style.top = "12px";
            el.style.right = "18px";
            el.style.left = "auto";
        }
    }

    function getProgresso() {
        return GM_getValue("tm_progresso", {
            pct: 0,
            titulo: "Auto-Sync",
            etapa: "Aguardando início...",
            detalhe: "",
            loteAtual: 1,
            totalLotes: 1,
            paisesLote: 0,
            totalPaises: 0,
            estado: "idle"
        });
    }

    function setProgresso(parcial) {
        if (!estaVisivel()) return;
        const atual = getProgresso();
        const novo = { ...atual, ...parcial };
        const nLotes = Math.max(1, Number(novo.totalLotes || 1));
        const lAtual = Math.min(nLotes, Math.max(1, Number(novo.loteAtual || 1)));
        if (typeof parcial.fracaoLote === "number") {
            const calc = Math.round(((lAtual - 1 + Math.max(0, Math.min(1, parcial.fracaoLote))) / nLotes) * 100);
            novo.pct = Math.max(atual.pct || 0, Math.min(99, calc));
        }
        if (typeof parcial.pct === "number") {
            novo.pct = Math.max(0, Math.min(100, Math.round(parcial.pct)));
        }
        GM_setValue("tm_progresso", novo);
        renderizarHUD(novo);
    }

    function pausarAutomacao() {
        if (estaPausado()) return;
        const status = GM_getValue("sync_status", "idle");
        if (status === "idle") return;

        const t0 = GM_getValue("tm_t0", null);
        const acum = t0 ? Math.max(0, Date.now() - Number(t0)) : Number(GM_getValue("tm_tempo_acumulado_ms", 0) || 0);
        GM_setValue("tm_tempo_acumulado_ms", acum);
        GM_setValue("tm_pausado", true);

        const prog = getProgresso();
        GM_setValue("tm_etapa_antes_pausa", prog.etapa || "");
        GM_setValue("tm_detalhe_antes_pausa", prog.detalhe || "");

        setProgresso({
            estado: "paused",
            etapa: "⏸ Pausado pelo usuário",
            detalhe: `Parado em: ${prog.etapa || "em andamento"}`
        });
    }

    function retomarAutomacao() {
        if (!estaPausado()) return;
        const acum = Number(GM_getValue("tm_tempo_acumulado_ms", 0) || 0);
        GM_setValue("tm_t0", Date.now() - acum);
        GM_setValue("tm_pausado", false);

        const etapaAnt = GM_getValue("tm_etapa_antes_pausa", "Retomando execução...");
        const detAnt = GM_getValue("tm_detalhe_antes_pausa", "");
        setProgresso({
            estado: "running",
            etapa: etapaAnt,
            detalhe: detAnt
        });
    }

    function pararAutomacao(fecharHud = false, msgCustom = null) {
        GM_deleteValue("tm_t0");
        GM_deleteValue("tm_tempo_acumulado_ms");
        GM_deleteValue("tm_modelo_idx");
        GM_deleteValue("tm_perm_stage");
        GM_deleteValue("sync_prompt_atual");
        GM_deleteValue("sync_resposta_json");
        GM_deleteValue("tm_active_ai_tab");
        GM_deleteValue("tm_lote_enviado");
        GM_deleteValue("tm_sig_enviada");
        GM_deleteValue("tm_etapa_antes_pausa");
        GM_deleteValue("tm_detalhe_antes_pausa");
        GM_deleteValue("tm_nova_aba_ts");
        GM_setValue("tm_pausado", false);
        GM_setValue("sync_status", "idle");

        if (fecharHud) {
            GM_setValue("tm_hud_visivel", false);
            GM_setValue("tm_hud_min_painel", false);
            GM_setValue("tm_hud_min_aistudio", false);
            GM_setValue("tm_progresso", {
                pct: 0,
                titulo: "Auto-Sync",
                etapa: "Fechado",
                detalhe: "",
                loteAtual: 1,
                totalLotes: 1,
                paisesLote: 0,
                totalPaises: 0,
                estado: "idle"
            });
            removerHUD();
        } else {
            const pAtual = getProgresso();
            GM_setValue("tm_progresso", {
                ...pAtual,
                estado: "stopped",
                etapa: msgCustom?.etapa || "⏹ Parado pelo usuário",
                detalhe: msgCustom?.detalhe || "Clique em 'Abrir Google AI Studio ↗' para iniciar novamente."
            });
            renderizarHUD(getProgresso());
        }
    }

    async function aguardarSePausado() {
        while (estaPausado()) {
            if (!estaVisivel() || GM_getValue("sync_status", "idle") === "idle") {
                return false;
            }
            await new Promise(r => setTimeout(r, 400));
        }
        return estaVisivel() && GM_getValue("sync_status", "idle") !== "idle";
    }

    function mkEl(tag, css, text = "") {
        const el = document.createElement(tag);
        if (css) el.style.cssText = css;
        if (text) el.textContent = text;
        return el;
    }

    function removerHUD() {
        document.querySelectorAll("#tm-macro-hud, #tm-macro-bubble").forEach(el => el.remove());
    }

    function habilitarArrasto(el, options = {}) {
        const { ignorarBotoes = true, onClickSemArrasto = null } = options;
        let arrastando = false;
        let moveu = false;
        let pointerIdAtivo = null;
        let startX = 0;
        let startY = 0;
        let origLeft = 0;
        let origTop = 0;
        let maxL = 0;
        let maxT = 0;

        el.style.touchAction = "none";

        el.addEventListener("pointerdown", (e) => {
            if (e.button !== 0) return;
            if (ignorarBotoes && e.target && e.target.closest("button")) return;

            const rect = el.getBoundingClientRect();
            arrastando = true;
            moveu = false;
            pointerIdAtivo = e.pointerId;
            startX = e.clientX;
            startY = e.clientY;
            origLeft = rect.left;
            origTop = rect.top;
            maxL = Math.max(8, window.innerWidth - rect.width - 8);
            maxT = Math.max(8, window.innerHeight - rect.height - 8);

            el.style.left = `${origLeft}px`;
            el.style.top = `${origTop}px`;
            el.style.right = "auto";
            el.style.cursor = "grabbing";
            try { el.setPointerCapture(e.pointerId); } catch (_) {}
            e.preventDefault();
        });

        el.addEventListener("pointermove", (e) => {
            if (!arrastando) return;
            const dx = e.clientX - startX;
            const dy = e.clientY - startY;
            if (!moveu && Math.hypot(dx, dy) > 4) moveu = true;
            if (!moveu) return;

            const novoL = Math.max(8, Math.min(maxL, origLeft + dx));
            const novoT = Math.max(8, Math.min(maxT, origTop + dy));
            el.style.left = `${novoL}px`;
            el.style.top = `${novoT}px`;
        });

        const finalizarArrasto = (e) => {
            if (!arrastando) return;
            arrastando = false;
            el.style.cursor = ignorarBotoes ? "grab" : "pointer";
            if (pointerIdAtivo !== null) {
                try { el.releasePointerCapture(pointerIdAtivo); } catch (_) {}
                pointerIdAtivo = null;
            }
            if (moveu) {
                const l = parseFloat(el.style.left) || el.getBoundingClientRect().left;
                const t = parseFloat(el.style.top) || el.getBoundingClientRect().top;
                salvarPosicao(l, t);
            } else if (onClickSemArrasto && e && e.type === "pointerup") {
                onClickSemArrasto();
            }
        };

        el.addEventListener("pointerup", finalizarArrasto);
        el.addEventListener("pointercancel", finalizarArrasto);
    }
"""