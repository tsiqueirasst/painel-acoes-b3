"""Script Tampermonkey embutido para automação Macro Global via Google AI Studio."""

_TM_PART_1 = r"""// ==UserScript==
// @name         Painel B3 ➔ Google AI Studio Macro Auto-Sync
// @namespace    https://github.com/tsiqueirasst/painel-acoes-b3
// @version      5.0
// @description  Automação contínua em lotes (Macro Global & Estúdio Livre de Gráficos) com HUD arrastável, captura completa sem corte e clique automático no painel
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
        GM_deleteValue("tm_modo_sync");
        GM_deleteValue("tm_est_load_seq");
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

_TM_PART_3 = r"""
    if (IS_AI_STUDIO) {
        if (EH_RELOAD) {
            pararAutomacao(true);
        }

        let emExecucao = false;

        if (estaVisivel()) {
            renderizarHUD(getProgresso());
        }

        function modeloAtualEhBloqueado() {
            const url = window.location.href.toLowerCase();
            if (url.includes("image") || url.includes("banana") || url.includes("transcribe") || url.includes("veo")) {
                return true;
            }
            const txt = (document.body?.innerText || "").toLowerCase();
            return (
                txt.includes("go further with ai studio") ||
                txt.includes("unlock nano banana") ||
                txt.includes("set up api billing") ||
                txt.includes("only available with a google ai")
            );
        }

        function encontrarInputPrompt() {
            const sels = [
                'ms-prompt-input textarea',
                'ms-autosize-textarea textarea',
                'textarea[placeholder*="Start typing" i]',
                'textarea[aria-label*="prompt" i]',
                'textarea[placeholder*="prompt" i]',
                'div[contenteditable="true"][role="textbox"]',
                'textarea'
            ];
            for (const s of sels) {
                const el = document.querySelector(s);
                if (el && el.offsetParent !== null) return el;
            }
            return null;
        }

        async function esperarInput(timeoutMs = 25000) {
            const t0 = Date.now();
            while (Date.now() - t0 < timeoutMs) {
                if (!(await aguardarSePausado())) return null;
                if (modeloAtualEhBloqueado()) return "BLOQUEADO";
                const el = encontrarInputPrompt();
                if (el) return el;
                await new Promise(r => setTimeout(r, 350));
            }
            return encontrarInputPrompt();
        }

        function encontrarBotaoRun() {
            const direto = document.querySelector('ms-run-button button, button[aria-label="Run"], button[aria-label="Executar"]');
            if (direto) return direto;
            const btns = Array.from(document.querySelectorAll('button'));
            return btns.find(b => {
                if (b.offsetParent === null) return false;
                const txt = (b.innerText || "").replace(/\s+/g, " ").trim().toLowerCase();
                const aria = (b.getAttribute("aria-label") || "").trim().toLowerCase();
                if (txt.includes("run settings") || aria.includes("run settings")) return false;
                return /^run(\s|$|ctrl)/.test(txt) || aria === "run" || /^executar(\s|$)/.test(txt);
            }) || null;
        }

        function estaGerando() {
            const stopBtn = document.querySelector(
                'button[aria-label*="Stop" i], ms-run-button button[aria-label*="Stop" i], button.stop-button'
            );
            if (stopBtn && stopBtn.offsetParent !== null) return true;

            const runWrap = document.querySelector('ms-run-button');
            if (runWrap) {
                const txtRun = (runWrap.innerText || "").toLowerCase();
                const iconTxt = (runWrap.querySelector('mat-icon')?.textContent || "").toLowerCase().trim();
                if (txtRun.includes("stop") || txtRun.includes("cancel") || iconTxt === "stop" || iconTxt === "stop_circle") {
                    return true;
                }
            }

            const turnos = Array.from(document.querySelectorAll('ms-chat-turn'));
            if (turnos.length > 0) {
                const ult = turnos[turnos.length - 1];
                if (ult.querySelector('mat-progress-spinner, [role="progressbar"], .loading-indicator')) {
                    return true;
                }
            }
            return false;
        }

        async function definirGoogleSearch(ativar) {
            const rodape = document.querySelector('ms-prompt-input, .prompt-input-container, footer, form') || document.body;

            if (!ativar) {
                const candidatosChip = Array.from(rodape.querySelectorAll('button, [role="button"], mat-icon'));
                for (const b of candidatosChip) {
                    const chip = b.closest('[class*="chip" i], [class*="tool" i], span, div');
                    const txtChip = (chip?.innerText || b.getAttribute("aria-label") || "").toLowerCase();
                    const bTxt = (b.innerText || b.getAttribute("aria-label") || "").toLowerCase().trim();
                    if (
                        txtChip.includes("grounding with google search") &&
                        (bTxt === "close" || bTxt === "×" || bTxt === "x" || bTxt.includes("remove") || bTxt.includes("remover") || b.tagName === "MAT-ICON" || !!b.querySelector("mat-icon, svg"))
                    ) {
                        try {
                            (b.closest("button") || b).click();
                            await new Promise(r => setTimeout(r, 350));
                        } catch (e) {}
                    }
                }
            } else {
                const textoRodape = (rodape.innerText || "").toLowerCase();
                if (textoRodape.includes("grounding with google search")) return true;
            }

            const switches = Array.from(document.querySelectorAll(
                'mat-slide-toggle, button[role="switch"], input[type="checkbox"]'
            ));
            for (const sw of switches) {
                let container = sw.parentElement;
                let achouSearch = false;
                for (let nivel = 0; nivel < 3 && container; nivel++) {
                    const txtC = (container.innerText || "").toLowerCase();
                    if (txtC.includes("google search") && !txtC.includes("maps") && txtC.length < 150) {
                        achouSearch = true;
                        break;
                    }
                    container = container.parentElement;
                }
                const ariaSw = (sw.getAttribute("aria-label") || "").toLowerCase();
                if (achouSearch || (ariaSw.includes("google search") && !ariaSw.includes("maps"))) {
                    const ligado =
                        sw.checked === true ||
                        sw.getAttribute("aria-checked") === "true" ||
                        sw.classList.contains("mat-checked") ||
                        sw.classList.contains("mdc-switch--selected") ||
                        !!sw.querySelector('[aria-checked="true"], .mdc-switch--selected');

                    if ((ativar && !ligado) || (!ativar && ligado)) {
                        try {
                            const btnClick = sw.querySelector('button[role="switch"], input') || sw;
                            btnClick.click();
                            await new Promise(r => setTimeout(r, 450));
                        } catch (e) {}
                    }
                    return true;
                }
            }
            return !ativar;
        }

        function textoModeloEhValidoGratuito(txtLower, cand) {
            const proibidos = ["paid", "image", "banana", "transcribe", "audio", "tts", "music", "video", "veo"];
            if (proibidos.some(p => txtLower.includes(p))) return false;
            const candSp = cand.replace(/-/g, " ");
            return txtLower.includes(candSp) || txtLower.includes(cand);
        }

        async function selecionarModeloDaLista(listaModelos, indiceInicio = 0) {
            if (indiceInicio >= listaModelos.length) return false;
            const painelSettings = document.querySelector('ms-run-settings, aside, [aria-label*="Run settings" i]') || document.body;
            const candidatos = Array.from(painelSettings.querySelectorAll('button, mat-select, [role="combobox"], ms-model-selector button'));
            const btnModelo = candidatos.find(b => {
                if (b.offsetParent === null) return false;
                const t = (b.innerText || b.getAttribute("aria-label") || "").toLowerCase();
                return (t.includes("gemini") || t.includes("hydrogen") || t.includes("flash") || t.includes("banana")) && !t.includes("start building") && !t.includes("build with");
            });

            if (!btnModelo) return false;

            const textoAtual = (btnModelo.innerText || "").toLowerCase();
            const alvo = listaModelos[indiceInicio];
            if (textoModeloEhValidoGratuito(textoAtual, alvo)) {
                return true;
            }

            setProgresso({
                fracaoLote: 0.20,
                etapa: "Etapa 3/6 · Selecionando modelo gratuito...",
                detalhe: `Tentando: ${alvo}`
            });

            btnModelo.click();
            await new Promise(r => setTimeout(r, 800));

            const overlays = Array.from(document.querySelectorAll('.cdk-overlay-container, mat-dialog-container, [role="dialog"], [role="listbox"]'));
            const escopoOpc = overlays.length > 0 ? overlays : [document];
            const opcoes = [];
            for (const esc of escopoOpc) {
                opcoes.push(...Array.from(esc.querySelectorAll(
                    'mat-option, [role="option"], [role="menuitem"], .mat-mdc-option, ms-model-option, button, [class*="model-card" i], [class*="model-item" i]'
                )).filter(el => el.offsetParent !== null));
            }

            for (let i = indiceInicio; i < listaModelos.length; i++) {
                const cand = listaModelos[i];
                const opAlvo = opcoes.find(o => textoModeloEhValidoGratuito((o.innerText || "").toLowerCase(), cand));
                if (opAlvo) {
                    opAlvo.click();
                    if (listaModelos === HIERARQUIA_MODELOS_GRATIS) {
                        GM_setValue("tm_modelo_idx", i);
                    }
                    await new Promise(r => setTimeout(r, 600));
                    return true;
                }
            }

            document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
            await new Promise(r => setTimeout(r, 300));
            return false;
        }

        function detectarErroNaPagina() {
            const turnos = Array.from(document.querySelectorAll('ms-chat-turn'));
            const ultimoTurnoTxt = turnos.length > 0 ? (turnos[turnos.length - 1].innerText || "").toLowerCase() : "";
            const toasts = Array.from(document.querySelectorAll('.mat-mdc-snack-bar-container, [role="alert"], .toast, .error-message, ms-toast'));
            const toastTxt = toasts.map(t => (t.innerText || "").toLowerCase()).join(" ");
            const bodyTxt = (document.body?.innerText || "").toLowerCase();
            const combinado = `${ultimoTurnoTxt} ${toastTxt}`;

            if (
                combinado.includes("permission denied") ||
                combinado.includes("permissão negada") ||
                combinado.includes("permissao negada") ||
                bodyTxt.includes("go further with ai studio") ||
                bodyTxt.includes("unlock nano banana")
            ) {
                return "permission_denied";
            }
            if (
                combinado.includes("resource has been exhausted") ||
                combinado.includes("quota exceeded") ||
                combinado.includes("rate limit") ||
                combinado.includes("too many requests")
            ) {
                return "quota";
            }
            return null;
        }

        function prepararPromptParaEnvio(promptOriginal, usarSearch) {
            if (usarSearch) return promptOriginal;
            return promptOriginal.replace(
                /^Ative a pesquisa na web \(Google Search\) e (?:busque|colete)[^\n]*\n/i,
                "Com base nos dados OFICIAIS mais recentes que você possuir (não utilize ferramenta de busca web, pois está desativada neste ambiente; NÃO recuse a resposta por falta de busca web — retorne o JSON diretamente preenchendo todos os valores confiáveis e usando null apenas onde não houver dado seguro):\n"
            );
        }

        function extrairJsonRespostaAtual() {
            const modoSync = GM_getValue("tm_modo_sync", "macro");
            const turnosModelo = Array.from(document.querySelectorAll(
                'ms-chat-turn[data-turn-role="model"], ms-chat-turn.model, [data-turn-role="model"]'
            ));
            const escopos = turnosModelo.length > 0
                ? [turnosModelo[turnosModelo.length - 1]]
                : [document.body];

            let melhorTexto = "";
            let qtdItensDetectados = 0;

            for (const esc of escopos) {
                const blocos = Array.from(esc.querySelectorAll('ms-code-block pre, pre code, pre, ms-cmark-node, ms-text-chunk'));
                for (let i = blocos.length - 1; i >= 0; i--) {
                    const codeChild = blocos[i].querySelector ? blocos[i].querySelector('code') : null;
                    const raw = ((codeChild ? codeChild.textContent : blocos[i].textContent) || blocos[i].innerText || "").trim();
                    if (!raw || raw.includes("Chaves aceitas:") || raw.includes("REGRAS DE FORMATO") || raw.includes("TEMA / OBJETIVO DO GRÁFICO:")) continue;

                    const mFence = raw.match(/```(?:json)?\s*([\s\S]*?)(?:```|$)/i);
                    const trecho = (mFence ? mFence[1] : raw).trim();

                    if (modoSync === "estudio_livre") {
                        const iObj = trecho.indexOf("{");
                        const iArr = trecho.indexOf("[");
                        let idxIni = -1;
                        let fechaChar = "}";
                        if (iObj !== -1 && (iArr === -1 || iObj < iArr)) {
                            idxIni = iObj;
                            fechaChar = "}";
                        } else if (iArr !== -1) {
                            idxIni = iArr;
                            fechaChar = "]";
                        }
                        if (idxIni === -1) continue;

                        const cand = trecho.slice(idxIni);
                        const matchesItem = cand.match(/"item"\s*:/g) || cand.match(/"valores"\s*:/g) || cand.match(/"nome"\s*:/g);
                        const nItens = matchesItem ? matchesItem.length : 0;
                        if (nItens > qtdItensDetectados) qtdItensDetectados = nItens;

                        const idxFim = cand.lastIndexOf(fechaChar);
                        const possivelJson = idxFim > 0 ? cand.slice(0, idxFim + 1) : cand;
                        if (possivelJson.length > melhorTexto.length) {
                            melhorTexto = possivelJson;
                        }
                        try {
                            const parsed = JSON.parse(possivelJson);
                            if (parsed && typeof parsed === "object" && Array.isArray(parsed.dados) && parsed.dados.length >= 1) {
                                return {
                                    completo: true,
                                    json: possivelJson,
                                    paisesDetectados: parsed.dados.length
                                };
                            }
                            if (Array.isArray(parsed) && parsed.length >= 1) {
                                return {
                                    completo: true,
                                    json: possivelJson,
                                    paisesDetectados: parsed.length
                                };
                            }
                        } catch (_) {}
                        continue;
                    }

                    const idxIni = trecho.indexOf("[");
                    if (idxIni === -1) continue;

                    const cand = trecho.slice(idxIni);
                    const matchesIso = cand.match(/"iso3"\s*:/g);
                    const nIso = matchesIso ? matchesIso.length : 0;
                    if (nIso > qtdItensDetectados) qtdItensDetectados = nIso;

                    if (nIso >= 1) {
                        const idxFim = cand.lastIndexOf("]");
                        const possivelJson = idxFim > 0 ? cand.slice(0, idxFim + 1) : cand;
                        if (possivelJson.length > melhorTexto.length) {
                            melhorTexto = possivelJson;
                        }
                        try {
                            const parsed = JSON.parse(possivelJson);
                            if (Array.isArray(parsed) && parsed.length >= 1) {
                                return {
                                    completo: true,
                                    json: possivelJson,
                                    paisesDetectados: parsed.length
                                };
                            }
                        } catch (_) {}
                    }
                }
            }
            return { completo: false, json: melhorTexto, paisesDetectados: qtdItensDetectados };
        }
"""

_TM_PART_4 = r"""
        async function processarPromptNoAiStudio() {
            if (emExecucao || !estaVisivel()) return;
            const promptFila = GM_getValue("sync_prompt_atual", null);
            const statusAtual = GM_getValue("sync_status", "idle");
            if (!promptFila || statusAtual !== "enviar_prompt") return;

            const novaAbaTs = Number(GM_getValue("tm_nova_aba_ts", 0) || 0);
            if (novaAbaTs > 0 && TAB_LOAD_TS < novaAbaTs - 3000 && Date.now() - novaAbaTs < 6000) {
                return;
            }

            GM_setValue("tm_active_ai_tab", TAB_ID);
            emExecucao = true;

            try {
                if (!(await aguardarSePausado())) return;

                let permStage = Number(GM_getValue("tm_perm_stage", 0) || 0);

                if (modeloAtualEhBloqueado()) {
                    GM_setValue("tm_perm_stage", 2);
                    GM_setValue("sync_status", "enviar_prompt");
                    window.location.href = "https://aistudio.google.com/prompts/new_chat?model=gemini-4-hydrogen";
                    return;
                }

                if (document.querySelectorAll('ms-chat-turn').length > 0) {
                    setProgresso({
                        fracaoLote: 0.08,
                        etapa: "Etapa 2/6 · Abrindo novo chat limpo...",
                        detalhe: "Iniciando sessão limpa para o lote"
                    });
                    GM_setValue("tm_nova_aba_ts", 0);
                    const modUrl = permStage === 1 ? "gemini-2.5-flash" : "gemini-4-hydrogen";
                    window.location.href = `https://aistudio.google.com/prompts/new_chat?model=${modUrl}`;
                    return;
                }

                const modoSyncAtual = GM_getValue("tm_modo_sync", "macro");
                const unidadeLbl = modoSyncAtual === "estudio_livre" ? "itens" : "países";
                const prog = getProgresso();
                const paisesNoLote = Math.max(1, Number(prog.paisesLote || (modoSyncAtual === "estudio_livre" ? 12 : 40)));

                setProgresso({
                    estado: "running",
                    fracaoLote: 0.12,
                    titulo: modoSyncAtual === "estudio_livre" ? "Estúdio Livre IA" : `Lote ${prog.loteAtual}/${prog.totalLotes}`,
                    etapa: "Etapa 2/6 · Conectado ao Google AI Studio",
                    detalhe: "Localizando caixa de prompt..."
                });

                const inputEl = await esperarInput();
                if (inputEl === "BLOQUEADO") {
                    GM_setValue("tm_perm_stage", 2);
                    GM_setValue("sync_status", "enviar_prompt");
                    window.location.href = "https://aistudio.google.com/prompts/new_chat?model=gemini-4-hydrogen";
                    return;
                }
                if (!inputEl) {
                    if (estaVisivel() && GM_getValue("sync_status", "idle") !== "idle") {
                        setProgresso({
                            etapa: "Erro · Caixa de prompt não encontrada",
                            detalhe: "Recarregue a página do Google AI Studio."
                        });
                    }
                    return;
                }

                if (!(await aguardarSePausado())) return;

                let indiceModelo = Number(GM_getValue("tm_modelo_idx", 0) || 0);
                let usarSearch = permStage < 2;

                if (permStage !== 1) {
                    await selecionarModeloDaLista(HIERARQUIA_MODELOS_GRATIS, indiceModelo);
                }

                if (!(await aguardarSePausado())) return;

                const detLoteStr = modoSyncAtual === "estudio_livre"
                    ? `${paisesNoLote} ${unidadeLbl} estimados`
                    : `Lote ${prog.loteAtual}/${prog.totalLotes} · ${paisesNoLote} ${unidadeLbl}`;

                setProgresso({
                    fracaoLote: 0.25,
                    etapa: usarSearch
                        ? "Etapa 3/6 · Garantindo Google Search..."
                        : "Etapa 3/6 · Rodando Gemini 4 Hydrogen (sem Search)...",
                    detalhe: detLoteStr
                });
                await definirGoogleSearch(usarSearch);

                if (!(await aguardarSePausado())) return;

                GM_setValue("sync_status", "digitando");
                setProgresso({
                    fracaoLote: 0.30,
                    etapa: "Etapa 4/6 · Inserindo e enviando prompt...",
                    detalhe: detLoteStr
                });

                const promptEnvio = prepararPromptParaEnvio(promptFila, usarSearch);

                inputEl.focus();
                if (inputEl.tagName === "TEXTAREA" || inputEl.tagName === "INPUT") {
                    const proto = inputEl.tagName === "TEXTAREA"
                        ? window.HTMLTextAreaElement.prototype
                        : window.HTMLInputElement.prototype;
                    const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
                    setter.call(inputEl, promptEnvio);
                    inputEl.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, data: promptEnvio, inputType: "insertText" }));
                    inputEl.dispatchEvent(new Event("input", { bubbles: true }));
                    inputEl.dispatchEvent(new Event("change", { bubbles: true }));
                } else {
                    inputEl.textContent = promptEnvio;
                    inputEl.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true }));
                }

                let btnRun = null;
                for (let k = 0; k < 24; k++) {
                    if (!(await aguardarSePausado())) return;
                    await new Promise(r => setTimeout(r, 250));
                    btnRun = encontrarBotaoRun();
                    if (btnRun && !btnRun.disabled && btnRun.getAttribute("aria-disabled") !== "true") break;
                }

                if (!(await aguardarSePausado())) return;

                if (btnRun && !btnRun.disabled) {
                    btnRun.click();
                } else {
                    inputEl.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", ctrlKey: true, bubbles: true }));
                }

                GM_setValue("sync_status", "aguardando_resposta");
                setProgresso({
                    fracaoLote: 0.35,
                    etapa: usarSearch
                        ? "Etapa 5/6 · Pesquisando na Web & gerando JSON..."
                        : "Etapa 5/6 · Gerando JSON (Gemini 4 Hydrogen)...",
                    detalhe: modoSyncAtual === "estudio_livre" ? "Aguardando resposta JSON do tema..." : `Lote ${prog.loteAtual}/${prog.totalLotes} · 0/${paisesNoLote} países`
                });

                const tEnvio = Date.now();
                const tLimite = tEnvio + 420000;
                let tempoSemStop = 0;
                let ultLenJson = 0;
                let tempoSemCrescer = 0;
                let capturou = false;

                while (Date.now() < tLimite) {
                    if (!(await aguardarSePausado())) return;
                    await new Promise(r => setTimeout(r, 1000));
                    if (!(await aguardarSePausado())) return;

                    const tipoErro = detectarErroNaPagina();
                    if (tipoErro === "permission_denied") {
                        if (permStage === 0) {
                            GM_setValue("tm_perm_stage", 1);
                            GM_setValue("sync_status", "enviar_prompt");
                            setProgresso({
                                etapa: "Etapa 3/6 · Search bloqueado no Free Tier...",
                                detalhe: "Testando Gemini 2.5 Flash com Search..."
                            });
                            window.location.href = "https://aistudio.google.com/prompts/new_chat?model=gemini-2.5-flash";
                            return;
                        }
                        if (permStage === 1) {
                            GM_setValue("tm_perm_stage", 2);
                            GM_setValue("sync_status", "enviar_prompt");
                            setProgresso({
                                etapa: "Etapa 3/6 · Desativando Search no Free Tier...",
                                detalhe: "Abrindo Gemini 4 Hydrogen gratuito..."
                            });
                            window.location.href = "https://aistudio.google.com/prompts/new_chat?model=gemini-4-hydrogen";
                            return;
                        }
                        pararAutomacao(false, {
                            etapa: "⛔ Permissão negada pelo Google AI Studio",
                            detalhe: "Verifique seu projeto/verificação de conta ou faturamento em aistudio.google.com."
                        });
                        return;
                    }

                    if (tipoErro === "quota") {
                        indiceModelo += 1;
                        GM_setValue("tm_modelo_idx", indiceModelo);
                        setProgresso({
                            etapa: "Etapa 3/6 · Cota atingida, trocando modelo...",
                            detalhe: `Tentando fallback gratuito #${indiceModelo + 1}`
                        });
                        await selecionarModeloDaLista(HIERARQUIA_MODELOS_GRATIS, indiceModelo);
                        await new Promise(r => setTimeout(r, 800));
                        if (!(await aguardarSePausado())) return;
                        const rBtn = encontrarBotaoRun();
                        if (rBtn && !rBtn.disabled) rBtn.click();
                        continue;
                    }

                    const gerandoAgora = estaGerando();
                    const ext = extrairJsonRespostaAtual();

                    if (ext.json.length !== ultLenJson) {
                        ultLenJson = ext.json.length;
                        tempoSemCrescer = 0;
                    } else if (ext.json.length > 0) {
                        tempoSemCrescer += 1000;
                    }

                    if (ext.paisesDetectados > 0) {
                        const frStream = 0.35 + 0.50 * Math.min(1, ext.paisesDetectados / paisesNoLote);
                        setProgresso({
                            fracaoLote: frStream,
                            etapa: modoSyncAtual === "estudio_livre" ? "Etapa 5/6 · Gerando JSON do Estúdio Livre..." : "Etapa 5/6 · Gerando JSON dos países...",
                            detalhe: modoSyncAtual === "estudio_livre"
                                ? `${ext.paisesDetectados} registros capturados`
                                : `Lote ${prog.loteAtual}/${prog.totalLotes} · ${Math.min(ext.paisesDetectados, paisesNoLote)}/${paisesNoLote} países capturados`
                        });
                    }

                    if (Date.now() - tEnvio < 4000) continue;

                    if (!gerandoAgora) tempoSemStop += 1000;
                    else tempoSemStop = 0;

                    const prontoStrict = ext.completo && (!gerandoAgora || tempoSemStop >= 2000 || tempoSemCrescer >= 3000);
                    const prontoFallback = !gerandoAgora && tempoSemStop >= 20000 && tempoSemCrescer >= 15000 && ext.paisesDetectados >= 1 && ext.json.length > 100;

                    if (prontoStrict || prontoFallback) {
                        if (!(await aguardarSePausado())) return;
                        setProgresso({
                            fracaoLote: 0.88,
                            etapa: "Etapa 6/6 · JSON capturado! Enviando ao Painel...",
                            detalhe: modoSyncAtual === "estudio_livre"
                                ? `${ext.paisesDetectados} registros prontos`
                                : `Lote ${prog.loteAtual}/${prog.totalLotes} · ${ext.paisesDetectados} países prontos`
                        });
                        GM_setValue("sync_resposta_json", ext.json);
                        GM_setValue("sync_status", "resposta_pronta");
                        GM_deleteValue("sync_prompt_atual");
                        capturou = true;
                        break;
                    }
                }

                if (!capturou && GM_getValue("sync_status", "idle") !== "idle") {
                    pararAutomacao(false, {
                        etapa: "⏱ Tempo limite esgotado (7 min)",
                        detalhe: "O modelo não concluiu o JSON a tempo. Clique em Abrir Google AI Studio ↗ para tentar novamente."
                    });
                }
            } finally {
                emExecucao = false;
            }
        }

        setTimeout(processarPromptNoAiStudio, 1200);
        GM_addValueChangeListener("sync_status", function (_name, _oldVal, newVal) {
            if (newVal === "enviar_prompt") {
                setTimeout(processarPromptNoAiStudio, 400);
            }
        });
        return;
    }

    pararAutomacao(true);

    let aplicandoNoPainel = false;

    function encontrarDocsPainel(docRaiz = document, depth = 0, out = []) {
        if (!docRaiz || depth > 4) return out;
        out.push(docRaiz);
        let iframes = [];
        try {
            iframes = Array.from(docRaiz.querySelectorAll("iframe"));
        } catch (e) {
            return out;
        }
        for (const ifr of iframes) {
            try {
                const subDoc = ifr.contentDocument || ifr.contentWindow?.document;
                if (subDoc) encontrarDocsPainel(subDoc, depth + 1, out);
            } catch (e) {}
        }
        return out;
    }

    function lerBridgeDoPainel(bridgeId = "mg-pr-data") {
        for (const doc of encontrarDocsPainel()) {
            try {
                const scriptData = doc.getElementById(bridgeId);
                if (scriptData && scriptData.textContent) {
                    const dados = JSON.parse(scriptData.textContent);
                    return { doc, dados };
                }
            } catch (e) {}
        }
        return null;
    }

    function textoCompletoPainel() {
        const partes = [];
        for (const doc of encontrarDocsPainel()) {
            try {
                if (doc.body && doc.body.innerText) partes.push(doc.body.innerText);
            } catch (e) {}
        }
        return partes.join("\n");
    }

    function encontrarTextareaJsonPainel(modo = "macro") {
        for (const doc of encontrarDocsPainel()) {
            try {
                if (modo === "estudio_livre") {
                    const taEst = doc.querySelector('textarea[aria-label*="Cole aqui os dados para o Estúdio"]')
                        || doc.querySelector('textarea[placeholder*="Estúdio Livre"]');
                    if (taEst) return { doc, ta: taEst };
                } else {
                    const ta = doc.querySelector('textarea[aria-label*="Cole aqui a resposta JSON"]')
                        || doc.querySelector('textarea[placeholder*="json"]');
                    if (ta) return { doc, ta };
                }
            } catch (e) {}
        }
        return null;
    }

    function encontrarBotaoAplicarPainel(modo = "macro") {
        const txtAlvo = modo === "estudio_livre" ? "Carregar Dados no Estúdio" : "Aplicar na Tabela";
        for (const doc of encontrarDocsPainel()) {
            try {
                const btns = Array.from(doc.querySelectorAll('button'));
                const btn = btns.find(b => (b.innerText || "").includes(txtAlvo));
                if (btn) return btn;
            } catch (e) {}
        }
        return null;
    }

    function dispararLoteParaAiStudio(dados, origemMsg, abrindoNovaAba = false, modo = "macro") {
        if (!dados || !dados.prompt) return false;

        GM_setValue("tm_modo_sync", modo);
        GM_setValue("tm_hud_visivel", true);
        GM_setValue("tm_pausado", false);
        GM_deleteValue("tm_tempo_acumulado_ms");
        if (abrindoNovaAba || !GM_getValue("tm_t0", null)) {
            GM_setValue("tm_t0", Date.now());
        }
        if (abrindoNovaAba) {
            GM_setValue("tm_modelo_idx", 0);
            GM_setValue("tm_perm_stage", 0);
            GM_setValue("tm_nova_aba_ts", Date.now());
        } else {
            GM_setValue("tm_nova_aba_ts", 0);
        }

        const loteAtual = Number(dados.lote_atual || 1);
        const totalLotes = Number(dados.total_lotes || 1);
        const qtdItens = Number(dados.paises_lote || 12);
        const totalItens = Number(dados.total_paises || qtdItens);

        GM_setValue("tm_lote_enviado", loteAtual);
        GM_setValue("tm_sig_enviada", dados.sig || "");
        GM_setValue("tm_est_load_seq", Number(dados.load_seq || 0));
        GM_setValue("sync_prompt_atual", dados.prompt);
        GM_setValue("sync_status", "enviar_prompt");

        setProgresso({
            estado: "running",
            pct: Math.round(((loteAtual - 1) / Math.max(1, totalLotes)) * 100),
            titulo: modo === "estudio_livre" ? "Estúdio Livre IA" : `Lote ${loteAtual}/${totalLotes}`,
            etapa: origemMsg || "Etapa 1/6 · Prompt enviado para a fila!",
            detalhe: modo === "estudio_livre"
                ? (dados.tema || "Coletando dados personalizados para o gráfico...")
                : `${qtdItens} países neste lote (${totalItens} no total)`,
            loteAtual,
            totalLotes,
            paisesLote: qtdItens,
            totalPaises: totalItens,
            fracaoLote: 0.05
        });
        return true;
    }

    async function aplicarRespostaNoPainel() {
        if (aplicandoNoPainel || !estaVisivel()) return;
        if (GM_getValue("sync_status", "idle") !== "resposta_pronta") return;
        const jsonResp = GM_getValue("sync_resposta_json", "");
        if (!jsonResp) return;

        const modo = GM_getValue("tm_modo_sync", "macro");
        const rotuloBtn = modo === "estudio_livre" ? "Carregar Dados no Estúdio" : "Aplicar na Tabela";

        aplicandoNoPainel = true;
        try {
            if (!(await aguardarSePausado())) return;

            const prog = getProgresso();
            setProgresso({
                fracaoLote: 0.92,
                etapa: modo === "estudio_livre" ? "Etapa 6/6 · Carregando dados no Estúdio Livre..." : "Etapa 6/6 · Aplicando JSON na tabela...",
                detalhe: modo === "estudio_livre" ? "Montando tabela editável e gráfico" : `Lote ${prog.loteAtual}/${prog.totalLotes}`
            });

            const achadoTa = encontrarTextareaJsonPainel(modo);
            if (!achadoTa) return;
            const { doc: docTa, ta: txtArea } = achadoTa;
            const winTa = docTa.defaultView || window;

            txtArea.focus();
            const setter = Object.getOwnPropertyDescriptor(winTa.HTMLTextAreaElement.prototype, "value").set;
            setter.call(txtArea, jsonResp);
            txtArea.dispatchEvent(new winTa.InputEvent("input", { bubbles: true, composed: true }));
            txtArea.dispatchEvent(new winTa.Event("change", { bubbles: true }));
            txtArea.dispatchEvent(new winTa.KeyboardEvent("keydown", { key: "Enter", ctrlKey: true, bubbles: true }));
            txtArea.blur();

            let btnAplicar = null;
            for (let i = 0; i < 120; i++) {
                if (!(await aguardarSePausado())) return;
                await new Promise(r => setTimeout(r, 250));
                btnAplicar = encontrarBotaoAplicarPainel(modo);
                if (btnAplicar && !btnAplicar.disabled && btnAplicar.getAttribute("aria-disabled") !== "true") {
                    break;
                }
                if (i > 0 && i % 12 === 0) {
                    txtArea.dispatchEvent(new winTa.Event("change", { bubbles: true }));
                    txtArea.blur();
                }
            }

            if (!(await aguardarSePausado())) return;

            if (btnAplicar && !btnAplicar.disabled) {
                btnAplicar.click();
                GM_setValue("sync_status", "aplicado");
                GM_deleteValue("sync_resposta_json");
                setProgresso({
                    fracaoLote: 0.97,
                    etapa: modo === "estudio_livre" ? "Etapa 6/6 · Finalizando gráfico no Estúdio..." : "Etapa 6/6 · Salvando dados e verificando próximo lote...",
                    detalhe: modo === "estudio_livre" ? "Pronto para manipular!" : `Lote ${prog.loteAtual}/${prog.totalLotes}`
                });
                aguardarProximoLoteOuFim(0, modo);
            } else {
                setProgresso({
                    etapa: `⚠️ Clique manualmente em '${rotuloBtn}'`,
                    detalhe: "O JSON já foi colado na caixa."
                });
            }
        } finally {
            aplicandoNoPainel = false;
        }
    }

    function inicializarNoPainel() {
        const resMacro = lerBridgeDoPainel("mg-pr-data");
        if (resMacro) {
            const { doc, dados } = resMacro;
            const linkAi = doc.getElementById("lnk-ai-mg-pr") || doc.querySelector('a[href*="aistudio.google.com"]');

            if (linkAi && linkAi.dataset.tmBound !== dados.sig) {
                linkAi.dataset.tmBound = dados.sig;
                linkAi.addEventListener("click", function () {
                    const atual = lerBridgeDoPainel("mg-pr-data")?.dados || dados;
                    dispararLoteParaAiStudio(atual, "Etapa 1/6 · Abrindo Google AI Studio...", true, "macro");
                });
            }
        }

        const resEst = lerBridgeDoPainel("mg-estudio-pr-data");
        if (resEst) {
            const { doc, dados } = resEst;
            const linkEst = doc.getElementById("lnk-ai-mg-estudio");

            if (linkEst && linkEst.dataset.tmBound !== dados.sig) {
                linkEst.dataset.tmBound = dados.sig;
                linkEst.addEventListener("click", function () {
                    const atual = lerBridgeDoPainel("mg-estudio-pr-data")?.dados || dados;
                    dispararLoteParaAiStudio(atual, "Etapa 1/6 · Abrindo Google AI Studio...", true, "estudio_livre");
                });
            }
        }

        if (estaVisivel() && !estaPausado() && GM_getValue("sync_status", "idle") === "resposta_pronta") {
            aplicarRespostaNoPainel();
        }
    }

    GM_addValueChangeListener("sync_status", function (_name, _oldVal, newVal) {
        if (newVal === "resposta_pronta") {
            aplicarRespostaNoPainel();
        }
    });

    async function aguardarProximoLoteOuFim(tentativas = 0, modoForcado = null) {
        if (!estaVisivel() || GM_getValue("sync_status", "idle") === "idle") return;
        if (!(await aguardarSePausado())) return;

        const modo = modoForcado || GM_getValue("tm_modo_sync", "macro");
        const txtBody = textoCompletoPainel();
        const loteEnv = Number(GM_getValue("tm_lote_enviado", 1) || 1);
        const sigEnv = GM_getValue("tm_sig_enviada", "");
        const bridgeId = modo === "estudio_livre" ? "mg-estudio-pr-data" : "mg-pr-data";
        const res = lerBridgeDoPainel(bridgeId);
        const dados = res?.dados;

        const estSeqEnv = Number(GM_getValue("tm_est_load_seq", 0) || 0);
        const concluiuEstudio = Boolean(
            modo === "estudio_livre" && dados && (dados.concluido || Number(dados.load_seq || 0) > estSeqEnv)
        );
        const concluiuMulti = txtBody.includes("Todos os") && txtBody.includes("lotes foram aplicados");
        const concluiuBridge = Boolean(dados && dados.concluido);
        const concluiuUnico = Boolean(
            modo === "macro" && dados && dados.total_lotes === 1 &&
            (txtBody.includes("IA concluída") || txtBody.includes("células atualizadas"))
        );
        const voltouAoLote1 = Boolean(
            modo === "macro" && dados && dados.total_lotes > 1 && loteEnv >= dados.total_lotes && dados.lote_atual === 1 && dados.sig !== sigEnv
        );

        if (concluiuEstudio || concluiuMulti || concluiuBridge || concluiuUnico || voltouAoLote1) {
            const t0 = GM_getValue("tm_t0", null);
            let tempoTotalTxt = "";
            if (t0) {
                const totalSec = Math.floor((Date.now() - Number(t0)) / 1000);
                const m = Math.floor(totalSec / 60);
                const s = totalSec % 60;
                tempoTotalTxt = m > 0 ? `${m}m ${s}s` : `${s} segundos`;
            }
            GM_deleteValue("tm_t0");
            GM_deleteValue("tm_tempo_acumulado_ms");
            GM_deleteValue("tm_modelo_idx");
            GM_deleteValue("tm_perm_stage");
            GM_deleteValue("tm_active_ai_tab");
            GM_deleteValue("tm_lote_enviado");
            GM_deleteValue("tm_sig_enviada");
            GM_deleteValue("tm_modo_sync");
            GM_deleteValue("tm_est_load_seq");
            GM_setValue("tm_pausado", false);
            GM_setValue("sync_status", "idle");

            setProgresso({
                estado: "done",
                pct: 100,
                titulo: "🎉 Concluído!",
                etapa: modo === "estudio_livre" ? "Dados prontos no Estúdio Livre!" : "100% finalizado e salvo!",
                detalhe: tempoTotalTxt ? `Tempo total: ${tempoTotalTxt}` : "Pronto para analisar."
            });
            if (modo === "estudio_livre") {
                alert(`🎉 Estúdio Livre Atualizado!\n\nTempo total: ${tempoTotalTxt || "concluído"}\nOs dados já estão na tabela editável e no gráfico.`);
            } else {
                alert(`🎉 Atualização Macro Global Concluída!\n\nTempo total: ${tempoTotalTxt || "concluído"}\nTodos os dados foram salvos permanentemente.`);
            }
            return;
        }

        if (modo === "macro" && dados && dados.sig !== sigEnv && dados.lote_atual > loteEnv) {
            inicializarNoPainel();
            dispararLoteParaAiStudio(dados, `Etapa 1/6 · Lote ${dados.lote_atual}/${dados.total_lotes} pronto! Enviando...`, false, "macro");
            return;
        }

        if (tentativas < 125) {
            setTimeout(() => aguardarProximoLoteOuFim(tentativas + 1, modo), 600);
        }
    }

    setInterval(inicializarNoPainel, 1000);
})();"""

TAMPERMONKEY_SCRIPT_MACRO = _TM_PART_1 + _TM_PART_2 + _TM_PART_3 + _TM_PART_4