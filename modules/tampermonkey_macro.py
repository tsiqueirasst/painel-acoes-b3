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

_TM_PART_2 = r"""
    function criarBolhaMinimizada() {
        if (!estaVisivel() || !estaMinimizado() || !document.body) return;
        document.querySelectorAll("#tm-macro-hud").forEach(el => el.remove());
        if (document.getElementById("tm-macro-bubble")) return;

        const bub = mkEl("div", `
            position: fixed; z-index: 2147483647;
            width: 52px; height: 52px; border-radius: 50%;
            background: rgba(11, 19, 38, 0.97); border: 2px solid #38bdf8;
            box-shadow: 0 8px 24px rgba(0,0,0,0.55), 0 0 16px rgba(56,189,248,0.42);
            display: flex; align-items: center; justify-content: center;
            cursor: pointer; user-select: none;
            box-sizing: border-box;
        `);
        bub.id = "tm-macro-bubble";
        bub.title = "Clique para expandir o Auto-Sync (ou arraste para mover)";

        const ico = mkEl("span", "font-size: 24px; line-height: 1; pointer-events: none;", ICONE_HUD);
        const badge = mkEl("span", `
            position: absolute; top: -5px; right: -6px;
            min-width: 22px; height: 18px; padding: 0 5px;
            border-radius: 999px; background: #0284c7; border: 1.5px solid #e0f2fe;
            color: #ffffff; font-family: system-ui, -apple-system, sans-serif;
            font-size: 10px; font-weight: 800;
            display: flex; align-items: center; justify-content: center;
            box-shadow: 0 2px 6px rgba(0,0,0,0.45); pointer-events: none;
        `, "0%");
        badge.id = "tm-bub-badge";

        bub.appendChild(ico);
        bub.appendChild(badge);
        document.body.appendChild(bub);
        aplicarPosicaoElemento(bub);

        habilitarArrasto(bub, {
            ignorarBotoes: false,
            onClickSemArrasto: () => {
                GM_setValue(MIN_KEY, false);
                renderizarHUD(getProgresso());
            }
        });
    }

    function criarPainelStatus() {
        if (!estaVisivel() || estaMinimizado() || !document.body) return;
        document.querySelectorAll("#tm-macro-bubble").forEach(el => el.remove());
        if (document.getElementById("tm-macro-hud")) return;

        const div = mkEl("div", `
            position: fixed; z-index: 2147483647;
            width: 365px; max-width: calc(100vw - 24px);
            background: rgba(11, 19, 38, 0.97); border: 1.5px solid #38bdf8;
            border-radius: 13px; padding: 11px 14px; color: #f8fafc;
            font-family: system-ui, -apple-system, sans-serif; font-size: 13px;
            box-shadow: 0 10px 28px rgba(0,0,0,0.55), 0 0 18px rgba(56,189,248,0.28);
            user-select: none; box-sizing: border-box;
            cursor: grab; will-change: left, top;
        `);
        div.id = "tm-macro-hud";

        const topRow = mkEl("div", "display:flex; align-items:flex-start; justify-content:space-between; gap:10px;");
        const leftWrap = mkEl("div", "display:flex; align-items:center; gap:9px; min-width:0; flex:1;");
        const ico = mkEl("span", "font-size:20px; flex-shrink:0;", ICONE_HUD);
        const infoCol = mkEl("div", "min-width:0; flex:1;");

        const titleLine = mkEl("div", "display:flex; align-items:center; gap:7px;");
        const titleSpan = mkEl("span", "font-weight:700; color:#38bdf8; font-size:12.5px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;", "Auto-Sync Macro");
        titleSpan.id = "tm-hud-title";
        const pctSpan = mkEl("span", "background:rgba(56,189,248,0.18); border:1px solid rgba(56,189,248,0.5); color:#7dd3fc; font-weight:800; font-size:11px; padding:1px 6px; border-radius:999px;", "0%");
        pctSpan.id = "tm-hud-pct";
        titleLine.appendChild(titleSpan);
        titleLine.appendChild(pctSpan);

        const descDiv = mkEl("div", "font-size:11.5px; color:#e2e8f0; margin-top:2px; line-height:1.25;", "Monitorando...");
        descDiv.id = "tm-hud-desc";
        const subDiv = mkEl("div", "font-size:10.5px; color:#94a3b8; margin-top:1px;", "");
        subDiv.id = "tm-hud-sub";

        infoCol.appendChild(titleLine);
        infoCol.appendChild(descDiv);
        infoCol.appendChild(subDiv);
        leftWrap.appendChild(ico);
        leftWrap.appendChild(infoCol);

        const rightWrap = mkEl("div", "display:flex; align-items:center; gap:5px; flex-shrink:0;");
        const timerDiv = mkEl("div", "background:rgba(15,23,42,0.85); border:1px solid rgba(148,163,184,0.3); border-radius:8px; padding:4px 8px; font-weight:800; color:#fbbf24; font-size:12px;", "00:00");
        timerDiv.id = "tm-hud-timer";

        const btnMin = mkEl("button", "background:rgba(56,189,248,0.14); border:1px solid rgba(56,189,248,0.38); color:#7dd3fc; border-radius:7px; padding:3px 7px; font-size:11px; font-weight:800; cursor:pointer;", "—");
        btnMin.id = "tm-hud-min";
        btnMin.type = "button";
        btnMin.title = "Minimizar para bolinha";

        const btnClose = mkEl("button", "background:rgba(148,163,184,0.14); border:1px solid rgba(148,163,184,0.35); color:#cbd5e1; border-radius:7px; padding:3px 7px; font-size:11px; font-weight:700; cursor:pointer;", "✕");
        btnClose.id = "tm-hud-close";
        btnClose.type = "button";
        btnClose.title = "Fechar Auto-Sync (só reabre ao clicar em Abrir Google AI Studio)";

        rightWrap.appendChild(timerDiv);
        rightWrap.appendChild(btnMin);
        rightWrap.appendChild(btnClose);

        topRow.appendChild(leftWrap);
        topRow.appendChild(rightWrap);

        const barOuter = mkEl("div", "margin-top:8px; width:100%; height:7px; background:rgba(30,41,59,0.95); border-radius:999px; overflow:hidden; border:1px solid rgba(148,163,184,0.2);");
        const barInner = mkEl("div", "width:0%; height:100%; background:linear-gradient(90deg,#0284c7,#38bdf8,#4ade80); transition:width 0.35s ease;");
        barInner.id = "tm-hud-bar";
        barOuter.appendChild(barInner);

        const actionsRow = mkEl("div", "display:flex; align-items:center; justify-content:flex-end; gap:6px; margin-top:8px;");
        const btnPause = mkEl("button", "background:rgba(245,158,11,0.16); border:1px solid rgba(245,158,11,0.5); color:#fcd34d; border-radius:7px; padding:4px 10px; font-size:11px; font-weight:700; cursor:pointer;", "⏸ Pausar");
        btnPause.id = "tm-hud-pause";
        btnPause.type = "button";

        const btnResume = mkEl("button", "display:none; background:rgba(34,197,94,0.18); border:1px solid rgba(34,197,94,0.55); color:#86efac; border-radius:7px; padding:4px 10px; font-size:11px; font-weight:700; cursor:pointer;", "▶ Retomar");
        btnResume.id = "tm-hud-resume";
        btnResume.type = "button";

        const btnStop = mkEl("button", "background:rgba(239,68,68,0.16); border:1px solid rgba(239,68,68,0.45); color:#fca5a5; border-radius:7px; padding:4px 10px; font-size:11px; font-weight:700; cursor:pointer;", "⏹ Parar");
        btnStop.id = "tm-hud-stop";
        btnStop.type = "button";

        actionsRow.appendChild(btnPause);
        actionsRow.appendChild(btnResume);
        actionsRow.appendChild(btnStop);

        div.appendChild(topRow);
        div.appendChild(barOuter);
        div.appendChild(actionsRow);
        document.body.appendChild(div);

        aplicarPosicaoElemento(div);
        habilitarArrasto(div, { ignorarBotoes: true });

        btnPause.addEventListener("click", pausarAutomacao);
        btnResume.addEventListener("click", retomarAutomacao);
        btnStop.addEventListener("click", () => pararAutomacao(false));
        btnMin.addEventListener("click", () => {
            GM_setValue(MIN_KEY, true);
            renderizarHUD(getProgresso());
        });
        btnClose.addEventListener("click", () => pararAutomacao(true));
    }

    function renderizarHUD(p) {
        try {
            if (!estaVisivel()) {
                removerHUD();
                return;
            }

            const pct = Math.max(0, Math.min(100, Number(p?.pct || 0)));
            const pausado = estaPausado();
            const statusSync = GM_getValue("sync_status", "idle");
            const paradoOuFim = statusSync === "idle" && (p?.estado === "stopped" || p?.estado === "done");

            if (estaMinimizado()) {
                criarBolhaMinimizada();
                const badge = document.getElementById("tm-bub-badge");
                const bub = document.getElementById("tm-macro-bubble");
                if (badge) {
                    if (pausado) {
                        badge.textContent = "⏸";
                        badge.style.background = "#d97706";
                    } else if (p?.estado === "done") {
                        badge.textContent = "✓";
                        badge.style.background = "#16a34a";
                    } else if (p?.estado === "stopped") {
                        badge.textContent = "⏹";
                        badge.style.background = "#dc2626";
                    } else {
                        badge.textContent = `${pct}%`;
                        badge.style.background = "#0284c7";
                    }
                }
                if (bub) {
                    bub.title = `${p?.titulo || "Auto-Sync"} (${pct}%) — ${p?.etapa || ""}\nClique para expandir ou arraste para mover`;
                }
                return;
            }

            criarPainelStatus();

            const tEl = document.getElementById("tm-hud-title");
            const pEl = document.getElementById("tm-hud-pct");
            const dEl = document.getElementById("tm-hud-desc");
            const sEl = document.getElementById("tm-hud-sub");
            const bEl = document.getElementById("tm-hud-bar");
            const btnPause = document.getElementById("tm-hud-pause");
            const btnResume = document.getElementById("tm-hud-resume");
            const btnStop = document.getElementById("tm-hud-stop");

            if (tEl && p?.titulo) tEl.textContent = p.titulo;
            if (pEl) pEl.textContent = `${pct}%`;
            if (dEl && p?.etapa) dEl.textContent = p.etapa;
            if (sEl) sEl.textContent = p?.detalhe || "";
            if (bEl) bEl.style.width = `${pct}%`;

            if (btnPause && btnResume && btnStop) {
                if (paradoOuFim) {
                    btnPause.style.display = "none";
                    btnResume.style.display = "none";
                    btnStop.style.display = "none";
                } else if (pausado) {
                    btnPause.style.display = "none";
                    btnResume.style.display = "inline-block";
                    btnStop.style.display = "inline-block";
                } else {
                    btnPause.style.display = "inline-block";
                    btnResume.style.display = "none";
                    btnStop.style.display = "inline-block";
                }
            }
        } catch (e) {
            console.warn("[Auto-Sync] Falha ao renderizar HUD:", e);
        }
    }

    function atualizarTimerLoop() {
        if (!estaVisivel() || estaMinimizado()) return;
        const timerEl = document.getElementById("tm-hud-timer");
        if (!timerEl) return;

        let deltaSec = 0;
        if (estaPausado()) {
            const acum = Number(GM_getValue("tm_tempo_acumulado_ms", 0) || 0);
            deltaSec = Math.floor(acum / 1000);
        } else {
            const t0 = GM_getValue("tm_t0", null);
            if (t0) deltaSec = Math.floor((Date.now() - Number(t0)) / 1000);
        }

        const m = Math.floor(deltaSec / 60);
        const s = deltaSec % 60;
        timerEl.textContent = `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    }

    setInterval(atualizarTimerLoop, 500);
    GM_addValueChangeListener("tm_progresso", (_n, _o, novo) => renderizarHUD(novo));
    GM_addValueChangeListener("tm_hud_visivel", (_n, _o, vis) => {
        if (!vis) removerHUD();
        else renderizarHUD(getProgresso());
    });
    GM_addValueChangeListener("tm_pausado", () => renderizarHUD(getProgresso()));
"""