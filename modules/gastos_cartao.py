"""Módulo de detalhamento de gastos do cartão de crédito (Open Finance Pluggy) e despesas manuais/Pix."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timedelta, timezone

import pandas as pd
import plotly.graph_objects as go
import requests

BRT = timezone(timedelta(hours=-3))

CATEGORIAS_GASTOS: list[str] = [
    "Alimentação & Mercado",
    "Restaurantes & Delivery",
    "Transporte & Combustível",
    "Lazer & Entretenimento",
    "Assinaturas & Streaming",
    "Saúde & Farmácia",
    "Moradia & Contas",
    "Compras & Vestuário",
    "Educação",
    "Viagens & Hospedagem",
    "Serviços & Taxas",
    "Outros",
]

CORES_CATEGORIAS: dict[str, str] = {
    "Alimentação & Mercado": "#22c55e",
    "Restaurantes & Delivery": "#f97316",
    "Transporte & Combustível": "#38bdf8",
    "Lazer & Entretenimento": "#a855f7",
    "Assinaturas & Streaming": "#ec4899",
    "Saúde & Farmácia": "#ef4444",
    "Moradia & Contas": "#eab308",
    "Compras & Vestuário": "#6366f1",
    "Educação": "#14b8a6",
    "Viagens & Hospedagem": "#06b6d4",
    "Serviços & Taxas": "#64748b",
    "Outros": "#94a3b8",
}

ICONES_CATEGORIAS: dict[str, str] = {
    "Alimentação & Mercado": "🛒",
    "Restaurantes & Delivery": "🍔",
    "Transporte & Combustível": "🚗",
    "Lazer & Entretenimento": "🎉",
    "Assinaturas & Streaming": "📺",
    "Saúde & Farmácia": "💊",
    "Moradia & Contas": "🏠",
    "Compras & Vestuário": "🛍️",
    "Educação": "📚",
    "Viagens & Hospedagem": "✈️",
    "Serviços & Taxas": "🧾",
    "Outros": "📦",
}

FORMAS_PAGAMENTO: list[str] = [
    "Cartão de Crédito",
    "Pix",
    "Débito",
    "Boleto",
    "Dinheiro",
    "Outro",
]

_CORES_FORMAS: dict[str, str] = {
    "Cartão de Crédito": "#3b82f6",
    "Pix": "#22c55e",
    "Débito": "#06b6d4",
    "Boleto": "#f59e0b",
    "Dinheiro": "#a855f7",
    "Outro": "#94a3b8",
}

_REGRAS_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("Restaurantes & Delivery", (
        "ifood", "rappi", "aiqfome", "ubereats", "uber eats", "99food", "ze delivery",
        "restaurante", "lanchonete", "pizzaria", "hamburguer", "burger", "sushi",
        "churrascaria", "cafe ", "cafeteria", "starbucks", "mcdonald", "bk ", "kfc",
        "subway", "outback", "bar ", "pub ", "boteco", "sorvete", "acai", "doceria",
        "panificadora", "padaria", "confeitaria",
    )),
    ("Alimentação & Mercado", (
        "supermercado", "mercado", "atacadao", "assai", "carrefour", "pao de acucar",
        "extra ", "sams club", "sam's club", "hortifruti", "sacolao", "acougue",
        "mercearia", "empório", "emporio", "hipermercado", "zaffari", "muffato",
        "guanabara", "mundial", "angeloni", "condor", "bistek", "dia brasil",
        "oxxo", "minuto pao", "hirota", "feira", "verdura",
    )),
    ("Transporte & Combustível", (
        "uber ", "uber*", "99app", "99pop", "99 *", "cabify", "indrive", "blablacar",
        "posto", "shell", "ipiranga", "petrobras", "br mania", "combustivel",
        "gasolina", "etanol", "estacionamento", "estapar", "sem parar", "veloe",
        "conectcar", "taggy", "pedagio", "metro ", "cptm", "bilhete unico", "onibus",
        "localiza", "movida", "unidas", "oficina", "pneu", "autope", "lava rapido",
    )),
    ("Assinaturas & Streaming", (
        "netflix", "spotify", "disney+", "disney plus", "hbo", "max.com", "prime video",
        "amazon prime", "apple.com/bill", "icloud", "google one", "youtube premium",
        "globoplay", "paramount", "deezer", "crunchyroll", "kindle", "chatgpt",
        "openai", "anthropic", "claude", "microsoft", "adobe", "canva", "notion",
        "meli+", "meli plus", "assinatura", "clube ", "xbox game pass", "playstation plus",
    )),
    ("Lazer & Entretenimento", (
        "cinema", "cinemark", "uci ", "kinoplex", "ingresso", "sympla", "eventim",
        "ticketmaster", "show ", "teatro", "museu", "parque", "boliche", "steam",
        "playstation", "nintendo", "xbox", "riot ", "epic games", "festa", "balada",
        "clube recreativo", "lazer", "entretenimento", "spotify", "jogos", "bet",
    )),
    ("Saúde & Farmácia", (
        "drogasil", "droga raia", "drogaraia", "pacheco", "drogaria", "farmacia",
        "panvel", "pague menos", "sao paulo", "nissei", "hospital", "clinica",
        "laboratorio", "fleury", "dasa", "exame", "consulta", "medico", "dentista",
        "odonto", "psicolog", "fisioterap", "otica", "unimed", "amil", "sulamerica",
        "bradesco saude", "plano de saude", "academia", "smartfit", "smart fit",
        "bluefit", "bio ritmo", "gympass", "wellhub", "totalpass",
    )),
    ("Moradia & Contas", (
        "aluguel", "condominio", "iptu", "enel", "light ", "cemig", "cpfl", "copel",
        "celesc", "equatorial", "neoenergia", "sabesp", "sanepar", "cedae", "corsan",
        "comgas", "gas ", "energia", "agua ", "esgoto", "internet", "vivo", "claro",
        "tim ", "oi ", "algar", "fibra", "telefone", "celular", "faxina", "diarista",
        "leroy merlin", "telhanorte", "camicado", "tok stok", "tok&stok", "mobly",
        "madeiramadeira", "seguro residencial",
    )),
    ("Viagens & Hospedagem", (
        "airbnb", "booking", "hoteis.com", "hotels.com", "hotel ", "pousada", "resort",
        "decolar", "latam", "gol ", "azul linhas", "passagem", "aereo", "rodoviaria",
        "clickbus", "buser", "expedia", "cvc", "agoda", "milhas", "smiles", "livelo",
    )),
    ("Educação", (
        "escola", "colegio", "faculdade", "universidade", "curso", "udemy", "coursera",
        "alura", "rocketseat", "hotmart", "eduzz", "kiwify", "livraria", "saraiva",
        "cultura ", "mensalidade", "ingles", "idioma", "pos graduacao", "mba",
    )),
    ("Compras & Vestuário", (
        "amazon", "mercado livre", "mercadolivre", "mercadopago", "shopee", "shein",
        "aliexpress", "magalu", "magazine luiza", "casas bahia", "americanas",
        "fast shop", "kabum", "pichau", "terabyte", "renner", "riachuelo", "c&a",
        "zara", "hering", "centauro", "netshoes", "nike", "adidas", "decathlon",
        "sephora", "boticario", "natura", "petz", "cobasi", "shopping",
    )),
    ("Serviços & Taxas", (
        "tarifa", "anuidade", "iof", "juros", "multa", "cartorio", "correios",
        "contador", "advogad", "seguro ", "porto seguro", "lavanderia", "barbearia",
        "salao", "cabeleireir", "estetica", "manicure", "petshop", "veterinari",
    )),
]

_MAPA_CAT_PLUGGY: list[tuple[str, tuple[str, ...]]] = [
    ("Restaurantes & Delivery", ("restaurant", "eating out", "food delivery", "bar", "fast food", "coffee", "restaurante", "delivery")),
    ("Alimentação & Mercado", ("grocer", "supermarket", "food", "alimenta", "mercado")),
    ("Transporte & Combustível", ("transport", "taxi", "ride", "gas station", "fuel", "parking", "toll", "automotive", "combust")),
    ("Assinaturas & Streaming", ("subscription", "streaming", "software", "digital", "music", "assinatura")),
    ("Lazer & Entretenimento", ("entertainment", "leisure", "recreation", "cinema", "gaming", "hobbies", "lazer", "entreten")),
    ("Saúde & Farmácia", ("health", "pharmacy", "medical", "hospital", "doctor", "dentist", "fitness", "gym", "saude", "farmac")),
    ("Moradia & Contas", ("housing", "rent", "utilities", "electricity", "water", "internet", "telecom", "phone", "home", "moradia", "conta")),
    ("Viagens & Hospedagem", ("travel", "airline", "flight", "hotel", "lodging", "accommodation", "viagem", "hosped")),
    ("Educação", ("education", "school", "university", "course", "books", "educa")),
    ("Compras & Vestuário", ("shopping", "clothing", "electronics", "apparel", "department", "pet", "compra", "vestu")),
    ("Serviços & Taxas", ("service", "fee", "tax", "interest", "insurance", "bank", "taxa", "tarifa", "servic", "seguro")),
]

_PALAVRAS_PAG_FATURA = (
    "pagamento recebido", "pagamento de fatura", "pagto fatura", "pagto de fatura",
    "pagamento efetuado", "debito automatico fatura", "credit card payment",
    "fatura paga", "pagamento cartao",
)

_PALAVRAS_SKIP_BANK = (
    "pagamento de fatura", "pagamento fatura", "fatura cartao", "cartao de credito",
    "rdb", "cdb", "lci", "lca", "caixinha", "tesouro direto", "aplicacao",
    "resgate", "investimento", "b3 ", "corretora", "nuinvest", "xp invest",
    "btg pactual", "mesma titularidade",
)


def _norm(txt: str) -> str:
    s = unicodedata.normalize("NFKD", str(txt or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s.lower()).strip()


def fmt_brl(val: float, casas: int = 2) -> str:
    s = f"{float(val or 0.0):,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _parse_data_iso(val) -> str:
    s = str(val or "").strip()
    if not s:
        return datetime.now(BRT).strftime("%Y-%m-%d")
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    try:
        dt = pd.to_datetime(s, errors="coerce")
        if pd.notna(dt):
            return dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    return datetime.now(BRT).strftime("%Y-%m-%d")


def categorizar_gasto(
    descricao: str,
    pluggy_cat: str = "",
    regras_custom: dict[str, str] | None = None,
) -> str:
    """Classifica um gasto em categoria PT-BR (regras do usuário > palavras-chave > Pluggy)."""
    desc_n = _norm(descricao)
    if regras_custom and desc_n:
        for padrao, cat in regras_custom.items():
            pn = _norm(padrao)
            if pn and pn in desc_n and cat in CATEGORIAS_GASTOS:
                return cat
    for cat, kws in _REGRAS_KEYWORDS:
        for kw in kws:
            if kw in desc_n:
                return cat
    cat_n = _norm(pluggy_cat)
    if cat_n:
        for cat, kws in _MAPA_CAT_PLUGGY:
            for kw in kws:
                if kw in cat_n:
                    return cat
    return "Outros"


def normalizar_transacao(tx: dict) -> dict | None:
    """Normaliza e valida um registro de transação para persistência compacta."""
    if not isinstance(tx, dict):
        return None
    try:
        valor = round(abs(float(tx.get("valor") or 0.0)), 2)
    except (TypeError, ValueError):
        valor = 0.0
    if valor <= 0.0:
        return None
    cat = str(tx.get("categoria") or "Outros").strip()
    if cat not in CATEGORIAS_GASTOS:
        cat = "Outros"
    forma = str(tx.get("forma_pagamento") or "Cartão de Crédito").strip()
    if forma not in FORMAS_PAGAMENTO:
        forma = "Outro"
    desc = str(tx.get("descricao") or "Despesa").strip()[:120]
    data_s = _parse_data_iso(tx.get("data"))
    origem = str(tx.get("origem") or "manual").strip()
    tx_id = str(tx.get("id") or "").strip()
    if not tx_id:
        raw_k = f"{origem}|{data_s}|{valor:.2f}|{desc}"
        tx_id = "tx_" + hashlib.md5(raw_k.encode("utf-8")).hexdigest()[:12]
    out = {
        "id": tx_id,
        "data": data_s,
        "descricao": desc,
        "valor": valor,
        "categoria": cat,
        "forma_pagamento": forma,
        "conta": str(tx.get("conta") or "").strip()[:60],
        "origem": origem,  # "of_credit" | "of_bank" | "manual" | "recorrente"
        "ignorar": bool(tx.get("ignorar", False)),
        "editado": bool(tx.get("editado", False)),
    }
    if tx.get("parcela"):
        out["parcela"] = str(tx["parcela"]).strip()[:16]
    if tx.get("pluggy_cat"):
        out["pluggy_cat"] = str(tx["pluggy_cat"]).strip()[:60]
    if tx.get("obs"):
        out["obs"] = str(tx["obs"]).strip()[:120]
    if tx.get("rec_id"):
        out["rec_id"] = str(tx["rec_id"]).strip()[:32]
    return out


def normalizar_lista_transacoes(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    vistos: set[str] = set()
    res: list[dict] = []
    for item in raw:
        n = normalizar_transacao(item)
        if n and n["id"] not in vistos:
            vistos.add(n["id"])
            res.append(n)
    res.sort(key=lambda x: (x["data"], x["id"]), reverse=True)
    return res


def normalizar_recorrente(rec: dict) -> dict | None:
    if not isinstance(rec, dict):
        return None
    try:
        valor = round(abs(float(rec.get("valor") or 0.0)), 2)
    except (TypeError, ValueError):
        valor = 0.0
    desc = str(rec.get("descricao") or "").strip()[:100]
    if valor <= 0.0 or not desc:
        return None
    cat = str(rec.get("categoria") or "Outros").strip()
    if cat not in CATEGORIAS_GASTOS:
        cat = "Outros"
    forma = str(rec.get("forma_pagamento") or "Pix").strip()
    if forma not in FORMAS_PAGAMENTO:
        forma = "Pix"
    try:
        dia = max(1, min(28, int(rec.get("dia_venc") or 5)))
    except (TypeError, ValueError):
        dia = 5
    rec_id = str(rec.get("id") or "").strip()
    if not rec_id:
        rec_id = "rec_" + hashlib.md5(f"{desc}|{valor:.2f}|{dia}".encode("utf-8")).hexdigest()[:10]
    return {
        "id": rec_id,
        "descricao": desc,
        "valor": valor,
        "categoria": cat,
        "forma_pagamento": forma,
        "dia_venc": dia,
        "conta": str(rec.get("conta") or "").strip()[:60],
        "ativa": bool(rec.get("ativa", True)),
    }


def normalizar_lista_recorrentes(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    res: list[dict] = []
    vistos: set[str] = set()
    for item in raw:
        n = normalizar_recorrente(item)
        if n and n["id"] not in vistos:
            vistos.add(n["id"])
            res.append(n)
    res.sort(key=lambda x: (not x["ativa"], x["dia_venc"], x["descricao"].lower()))
    return res


def aplicar_recorrentes_no_mes(
    transacoes: list[dict],
    recorrentes: list[dict],
    ym: str,
) -> tuple[list[dict], int]:
    """Lança as despesas recorrentes ativas no mês YYYY-MM sem duplicar."""
    if not re.match(r"^\d{4}-\d{2}$", str(ym or "")):
        return list(transacoes), 0
    existentes_chaves = {
        (t.get("rec_id"), str(t.get("data") or "")[:7])
        for t in transacoes
        if t.get("rec_id")
    }
    novas = list(transacoes)
    n_add = 0
    for r in recorrentes:
        if not r.get("ativa", True):
            continue
        if (r["id"], ym) in existentes_chaves:
            continue
        dia = max(1, min(28, int(r.get("dia_venc") or 5)))
        tx = normalizar_transacao({
            "id": f"rec_{r['id']}_{ym}",
            "data": f"{ym}-{dia:02d}",
            "descricao": r["descricao"],
            "valor": r["valor"],
            "categoria": r["categoria"],
            "forma_pagamento": r["forma_pagamento"],
            "conta": r.get("conta") or "Fixa Mensal",
            "origem": "recorrente",
            "rec_id": r["id"],
        })
        if tx:
            novas.append(tx)
            n_add += 1
    return normalizar_lista_transacoes(novas), n_add


def _paginar_transacoes_pluggy(
    headers: dict,
    acc_id: str,
    dt_from: str,
    dt_to: str,
    max_pages: int = 10,
) -> list[dict]:
    """Lista transações via Pluggy GET /v2/transactions (paginação por cursor `next`)."""
    itens: list[dict] = []
    url_cur: str | None = (
        f"https://api.pluggy.ai/v2/transactions?accountId={acc_id}"
        f"&dateFrom={dt_from}&dateTo={dt_to}"
    )
    usou_legado = False
    for pg in range(1, max_pages + 1):
        if not url_cur:
            break
        r = requests.get(url_cur, headers=headers, timeout=20)
        if r.status_code != 200:
            if pg == 1 and not usou_legado and r.status_code in (404, 405):
                # Fallback para apps legados caso /v2 não esteja disponível
                usou_legado = True
                for pg_l in range(1, max_pages + 1):
                    url_l = (
                        f"https://api.pluggy.ai/transactions?accountId={acc_id}"
                        f"&from={dt_from}&to={dt_to}&pageSize=500&page={pg_l}"
                    )
                    r_l = requests.get(url_l, headers=headers, timeout=20)
                    if r_l.status_code != 200:
                        raise RuntimeError(f"HTTP {r_l.status_code}: {(r_l.text or '')[:200]}")
                    js_l = r_l.json() or {}
                    res_l = js_l.get("results") or []
                    if not res_l:
                        break
                    itens.extend(res_l)
                    if pg_l >= int(js_l.get("totalPages") or 1):
                        break
                return itens
            raise RuntimeError(f"HTTP {r.status_code}: {(r.text or '')[:220]}")
        js = r.json() or {}
        res = js.get("results") or []
        if res:
            itens.extend(res)
        nxt = js.get("next")
        if not nxt or not res:
            break
        nxt_s = str(nxt).strip()
        if nxt_s.startswith("http"):
            url_cur = nxt_s
        elif nxt_s.startswith("?"):
            url_cur = f"https://api.pluggy.ai/v2/transactions{nxt_s}"
        else:
            url_cur = f"https://api.pluggy.ai/v2/transactions?{nxt_s}"
    return itens


def buscar_transacoes_cartao_pluggy(
    api_key: str,
    item_ids: list[str],
    dias_atras: int = 180,
    incluir_bank_saidas: bool = False,
    apelidos_por_item: dict[str, str] | None = None,
    regras_custom: dict[str, str] | None = None,
) -> dict:
    """Busca transações de cartões (CREDIT) e opcionalmente saídas/Pix (BANK) via Pluggy."""
    headers = {"X-API-KEY": api_key}
    hoje = datetime.now(BRT).date()
    dt_from = (hoje - timedelta(days=max(7, int(dias_atras or 180)))).strftime("%Y-%m-%d")
    dt_to = (hoje + timedelta(days=2)).strftime("%Y-%m-%d")
    apelidos = {str(k).strip().lower(): str(v).strip() for k, v in (apelidos_por_item or {}).items()}

    transacoes: list[dict] = []
    contas_resumo: list[dict] = []
    erros: list[str] = []
    total_faturas = 0.0

    tipos_consulta = ("CREDIT", "BANK") if incluir_bank_saidas else ("CREDIT",)

    for it_id in item_ids:
        it_low = str(it_id or "").strip().lower()
        if not it_low:
            continue
        apelido = apelidos.get(it_low, "")
        for acc_type in tipos_consulta:
            try:
                url_acc = f"https://api.pluggy.ai/accounts?itemId={it_low}&type={acc_type}"
                r_acc = requests.get(url_acc, headers=headers, timeout=14)
                if r_acc.status_code != 200:
                    if acc_type == "CREDIT":
                        erros.append(f"Item {it_low[:8]}: HTTP {r_acc.status_code} ao listar contas {acc_type}.")
                    continue
                accs = (r_acc.json() or {}).get("results") or []
            except Exception as exc:
                erros.append(f"Item {it_low[:8]} ({acc_type}): {exc}")
                continue

            for acc in accs:
                acc_id = str(acc.get("id") or "").strip()
                if not acc_id:
                    continue
                nm_raw = str(acc.get("name") or acc.get("marketingName") or acc_type).strip()
                nm_conta = f"{apelido} · {nm_raw}" if (apelido and apelido.lower() not in nm_raw.lower()) else nm_raw
                bal = float(acc.get("balance") or 0.0)
                if acc_type == "CREDIT" and bal > 0.0:
                    total_faturas += bal
                try:
                    txs_raw = _paginar_transacoes_pluggy(headers, acc_id, dt_from, dt_to)
                except Exception as exc:
                    erros.append(f"{nm_conta}: {exc}")
                    continue
                contas_resumo.append({
                    "nome": nm_conta,
                    "tipo": acc_type,
                    "balance": round(bal, 2),
                    "qtd_tx": len(txs_raw),
                })

                for raw in txs_raw:
                    raw_id = str(raw.get("id") or "").strip()
                    if not raw_id:
                        continue
                    try:
                        amt_raw = float(raw.get("amount") or 0.0)
                    except (TypeError, ValueError):
                        continue
                    if abs(amt_raw) < 0.01:
                        continue
                    tx_type = str(raw.get("type") or "").upper().strip()
                    merchant = raw.get("merchant") or {}
                    nm_merch = str(merchant.get("name") or merchant.get("businessName") or "").strip()
                    desc_raw = str(raw.get("description") or raw.get("descriptionRaw") or "").strip()
                    desc = nm_merch if (nm_merch and len(nm_merch) >= 3) else (desc_raw or "Sem descrição")
                    desc_n = _norm(f"{desc} {desc_raw}")
                    pluggy_cat = str(raw.get("category") or "").strip()
                    dt_s = _parse_data_iso(raw.get("date"))

                    if acc_type == "CREDIT":
                        eh_pag = any(p in desc_n for p in _PALAVRAS_PAG_FATURA) or "credit card payment" in _norm(pluggy_cat)
                        eh_estorno = (tx_type == "CREDIT") or (amt_raw < 0 and tx_type != "DEBIT")
                        meta_cc = raw.get("creditCardMetadata") or {}
                        inst_n = meta_cc.get("installmentNumber")
                        inst_t = meta_cc.get("totalInstallments")
                        parcela_s = f"{int(inst_n)}/{int(inst_t)}" if (inst_n and inst_t and int(inst_t) > 1) else ""
                        tx_norm = normalizar_transacao({
                            "id": f"of_{raw_id}",
                            "data": dt_s,
                            "descricao": desc,
                            "valor": abs(amt_raw),
                            "categoria": categorizar_gasto(f"{desc} {desc_raw}", pluggy_cat, regras_custom),
                            "forma_pagamento": "Cartão de Crédito",
                            "conta": nm_conta,
                            "origem": "of_credit",
                            "ignorar": bool(eh_pag or eh_estorno),
                            "parcela": parcela_s,
                            "pluggy_cat": pluggy_cat,
                            "obs": "Pagamento de fatura" if eh_pag else ("Estorno/Crédito" if eh_estorno else ""),
                        })
                        if tx_norm:
                            transacoes.append(tx_norm)
                    else:
                        # BANK: apenas saídas (DEBIT) que não sejam fatura de cartão nem investimentos
                        if tx_type != "DEBIT" and amt_raw >= 0:
                            continue
                        if any(k in desc_n for k in _PALAVRAS_SKIP_BANK):
                            continue
                        if "pix" in desc_n:
                            forma = "Pix"
                        elif "boleto" in desc_n or "titulo" in desc_n or "darf" in desc_n:
                            forma = "Boleto"
                        else:
                            forma = "Débito"
                        tx_norm = normalizar_transacao({
                            "id": f"of_{raw_id}",
                            "data": dt_s,
                            "descricao": desc,
                            "valor": abs(amt_raw),
                            "categoria": categorizar_gasto(f"{desc} {desc_raw}", pluggy_cat, regras_custom),
                            "forma_pagamento": forma,
                            "conta": nm_conta,
                            "origem": "of_bank",
                            "ignorar": False,
                            "pluggy_cat": pluggy_cat,
                        })
                        if tx_norm:
                            transacoes.append(tx_norm)

    return {
        "transacoes": transacoes,
        "contas": contas_resumo,
        "total_faturas": round(total_faturas, 2),
        "erros": erros,
    }


def mesclar_transacoes_of(
    atuais: list[dict],
    novas: list[dict],
    regras_custom: dict[str, str] | None = None,
) -> tuple[list[dict], int, int]:
    """Mescla transações do Open Finance preservando edições manuais do usuário."""
    mapa = {t["id"]: dict(t) for t in normalizar_lista_transacoes(atuais)}
    n_add = 0
    n_upd = 0
    for tx in novas:
        tn = normalizar_transacao(tx)
        if not tn:
            continue
        if tn["id"] in mapa:
            ex = mapa[tn["id"]]
            if ex.get("editado"):
                # Preserva edição do usuário, atualiza apenas metadados auxiliares
                if tn.get("parcela") and not ex.get("parcela"):
                    ex["parcela"] = tn["parcela"]
                if tn.get("pluggy_cat") and not ex.get("pluggy_cat"):
                    ex["pluggy_cat"] = tn["pluggy_cat"]
                continue
            ex["conta"] = tn["conta"] or ex.get("conta", "")
            if tn.get("parcela"):
                ex["parcela"] = tn["parcela"]
            if tn.get("pluggy_cat"):
                ex["pluggy_cat"] = tn["pluggy_cat"]
            if regras_custom:
                ex["categoria"] = categorizar_gasto(ex["descricao"], ex.get("pluggy_cat", ""), regras_custom)
            n_upd += 1
        else:
            mapa[tn["id"]] = tn
            n_add += 1
    return normalizar_lista_transacoes(list(mapa.values())), n_add, n_upd


def _layout_escuro(titulo: str = "", altura: int = 360) -> dict:
    return dict(
        title=dict(text=titulo, font=dict(size=14, color="#f8fafc"), x=0.02, y=0.97) if titulo else None,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#e2e8f0", size=12),
        height=altura,
        margin=dict(l=16, r=16, t=44 if titulo else 18, b=28),
        legend=dict(
            font=dict(size=11.5, color="#cbd5e1"),
            bgcolor="rgba(0,0,0,0)",
        ),
        hoverlabel=dict(bgcolor="#0f172a", bordercolor="#334155", font=dict(color="#f8fafc", size=12)),
    )


def criar_fig_categorias_pizza(df: pd.DataFrame, modo: str = "rosca") -> go.Figure:
    grp = df.groupby("categoria", as_index=False)["valor"].sum().sort_values("valor", ascending=False)
    labels = grp["categoria"].tolist()
    vals = grp["valor"].tolist()
    cores = [CORES_CATEGORIAS.get(c, "#94a3b8") for c in labels]
    hole = 0.56 if modo == "rosca" else 0.0
    total = sum(vals)
    fig = go.Figure(go.Pie(
        labels=labels,
        values=vals,
        hole=hole,
        marker=dict(colors=cores, line=dict(color="#0b1120", width=1.6)),
        textinfo="percent",
        textposition="inside",
        insidetextfont=dict(color="#f8fafc", size=12),
        hovertemplate="<b>%{label}</b><br>R$ %{value:,.2f} (%{percent})<extra></extra>",
        sort=False,
    ))
    lay = _layout_escuro("Distribuição por Categoria (%)", 370)
    lay["legend"] = dict(orientation="v", x=1.02, y=0.5, font=dict(size=11, color="#cbd5e1"))
    if modo == "rosca":
        lay["annotations"] = [dict(
            text=f"<b>Total</b><br>R$ {fmt_brl(total)}",
            x=0.5, y=0.5, font=dict(size=14, color="#f8fafc"), showarrow=False,
        )]
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_categorias_barras(df: pd.DataFrame) -> go.Figure:
    grp = df.groupby("categoria", as_index=False)["valor"].sum().sort_values("valor", ascending=True)
    total = float(grp["valor"].sum()) or 1.0
    pcts = (grp["valor"] / total * 100.0).tolist()
    cores = [CORES_CATEGORIAS.get(c, "#94a3b8") for c in grp["categoria"]]
    textos = [f"R$ {fmt_brl(v)} ({fmt_brl(p, 1)}%)" for v, p in zip(grp["valor"], pcts)]
    fig = go.Figure(go.Bar(
        x=grp["valor"],
        y=[f"{ICONES_CATEGORIAS.get(c, '•')} {c}" for c in grp["categoria"]],
        orientation="h",
        marker=dict(color=cores, line=dict(width=0)),
        text=textos,
        textposition="outside",
        textfont=dict(color="#e2e8f0", size=11),
        hovertemplate="<b>%{y}</b><br>R$ %{x:,.2f}<extra></extra>",
    ))
    lay = _layout_escuro("Ranking de Categorias (R$ e %)", max(320, 34 * len(grp) + 80))
    lay["margin"] = dict(l=10, r=135, t=44, b=28)
    lay["xaxis"] = dict(showgrid=True, gridcolor="rgba(148,163,184,0.14)", tickprefix="R$ ", zeroline=False)
    lay["yaxis"] = dict(showgrid=False)
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_top_estabelecimentos(df: pd.DataFrame, top_n: int = 12) -> go.Figure:
    grp = df.groupby("descricao", as_index=False)["valor"].sum().sort_values("valor", ascending=False).head(top_n)
    grp = grp.iloc[::-1]
    nomes = [s if len(s) <= 28 else s[:26] + "…" for s in grp["descricao"]]
    fig = go.Figure(go.Bar(
        x=grp["valor"],
        y=nomes,
        orientation="h",
        marker=dict(color="#38bdf8"),
        text=[f"R$ {fmt_brl(v)}" for v in grp["valor"]],
        textposition="outside",
        textfont=dict(color="#e2e8f0", size=11),
        customdata=grp["descricao"],
        hovertemplate="<b>%{customdata}</b><br>R$ %{x:,.2f}<extra></extra>",
    ))
    lay = _layout_escuro(f"Top {len(grp)} Estabelecimentos / Despesas", max(320, 30 * len(grp) + 80))
    lay["margin"] = dict(l=10, r=105, t=44, b=28)
    lay["xaxis"] = dict(showgrid=True, gridcolor="rgba(148,163,184,0.14)", tickprefix="R$ ")
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_evolucao_mensal(df: pd.DataFrame, agrupar_por: str = "categoria") -> go.Figure:
    tmp = df.copy()
    tmp["mes"] = tmp["data"].astype(str).str.slice(0, 7)
    col = "categoria" if agrupar_por == "categoria" else "forma_pagamento"
    pal = CORES_CATEGORIAS if col == "categoria" else _CORES_FORMAS
    piv = tmp.pivot_table(index="mes", columns=col, values="valor", aggfunc="sum", fill_value=0.0).sort_index()
    meses_lbl = [f"{m[5:7]}/{m[2:4]}" for m in piv.index]
    fig = go.Figure()
    for nome in piv.columns:
        fig.add_trace(go.Bar(
            name=nome,
            x=meses_lbl,
            y=piv[nome].tolist(),
            marker=dict(color=pal.get(nome, "#94a3b8")),
            hovertemplate=f"<b>{nome}</b><br>%{{x}}: R$ %{{y:,.2f}}<extra></extra>",
        ))
    totais = piv.sum(axis=1).tolist()
    fig.add_trace(go.Scatter(
        x=meses_lbl,
        y=totais,
        mode="text",
        text=[f"R$ {fmt_brl(t, 0)}" for t in totais],
        textposition="top center",
        textfont=dict(size=10.5, color="#f8fafc"),
        showlegend=False,
        hoverinfo="skip",
    ))
    titulo = "Evolução Mensal por Categoria" if col == "categoria" else "Evolução Mensal: Cartão vs Pix / Outros"
    lay = _layout_escuro(titulo, 380)
    lay["barmode"] = "stack"
    lay["legend"] = dict(orientation="h", y=-0.22, font=dict(size=10.5, color="#cbd5e1"))
    lay["margin"] = dict(l=16, r=16, t=46, b=72)
    lay["yaxis"] = dict(showgrid=True, gridcolor="rgba(148,163,184,0.14)", tickprefix="R$ ")
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_por_dia(df: pd.DataFrame, modo: str = "dia_mes") -> go.Figure:
    dts = pd.to_datetime(df["data"], errors="coerce")
    tmp = df.copy()
    if modo == "dia_semana":
        nomes_ds = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
        tmp["k"] = dts.dt.dayofweek
        grp = tmp.groupby("k", as_index=False)["valor"].sum().set_index("k").reindex(range(7), fill_value=0.0)
        xs = nomes_ds
        ys = grp["valor"].tolist()
        cor = "#a855f7"
        titulo = "Gastos por Dia da Semana"
    else:
        tmp["k"] = dts.dt.day
        grp = tmp.groupby("k", as_index=False)["valor"].sum().sort_values("k")
        xs = [f"{int(d):02d}" for d in grp["k"]]
        ys = grp["valor"].tolist()
        cor = "#22c55e"
        titulo = "Gastos por Dia do Mês"
    fig = go.Figure(go.Bar(
        x=xs,
        y=ys,
        marker=dict(color=cor),
        hovertemplate="<b>%{x}</b><br>R$ %{y:,.2f}<extra></extra>",
    ))
    lay = _layout_escuro(titulo, 330)
    lay["yaxis"] = dict(showgrid=True, gridcolor="rgba(148,163,184,0.14)", tickprefix="R$ ")
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_treemap(df: pd.DataFrame) -> go.Figure:
    grp = df.groupby(["categoria", "descricao"], as_index=False)["valor"].sum()
    cats = grp["categoria"].unique().tolist()
    labels: list[str] = ["Total"]
    parents: list[str] = [""]
    values: list[float] = [float(grp["valor"].sum())]
    colors: list[str] = ["#1e293b"]
    for c in cats:
        sub = grp[grp["categoria"] == c]
        labels.append(c)
        parents.append("Total")
        values.append(float(sub["valor"].sum()))
        colors.append(CORES_CATEGORIAS.get(c, "#94a3b8"))
        for _, row in sub.iterrows():
            nm = str(row["descricao"])
            labels.append(f"{nm} ({c})" if nm in labels else nm)
            parents.append(c)
            values.append(float(row["valor"]))
            colors.append(CORES_CATEGORIAS.get(c, "#94a3b8"))
    fig = go.Figure(go.Treemap(
        labels=labels,
        parents=parents,
        values=values,
        branchvalues="total",
        marker=dict(colors=colors, line=dict(color="#0f172a", width=1.4)),
        textinfo="label+value+percent parent",
        hovertemplate="<b>%{label}</b><br>R$ %{value:,.2f}<br>%{percentParent:.1%} da categoria<extra></extra>",
    ))
    lay = _layout_escuro("Mapa de Gastos (Categoria → Estabelecimento)", 420)
    lay["margin"] = dict(l=8, r=8, t=42, b=10)
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_formas_pagamento(df: pd.DataFrame) -> go.Figure:
    grp = df.groupby("forma_pagamento", as_index=False)["valor"].sum().sort_values("valor", ascending=False)
    cores = [_CORES_FORMAS.get(f, "#94a3b8") for f in grp["forma_pagamento"]]
    total = float(grp["valor"].sum()) or 1.0
    fig = go.Figure(go.Pie(
        labels=grp["forma_pagamento"],
        values=grp["valor"],
        hole=0.55,
        marker=dict(colors=cores, line=dict(color="#0b1120", width=1.6)),
        textinfo="label+percent",
        hovertemplate="<b>%{label}</b><br>R$ %{value:,.2f} (%{percent})<extra></extra>",
    ))
    lay = _layout_escuro("Cartão vs Pix / Outras Formas", 340)
    lay["annotations"] = [dict(
        text=f"<b>Total</b><br>R$ {fmt_brl(total)}",
        x=0.5, y=0.5, font=dict(size=13, color="#f8fafc"), showarrow=False,
    )]
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_orcamento(gastos_por_cat: dict[str, float], metas_cat: dict[str, float]) -> go.Figure:
    cats = [c for c in CATEGORIAS_GASTOS if float(metas_cat.get(c) or 0.0) > 0.0]
    cats.reverse()
    reais = [float(gastos_por_cat.get(c) or 0.0) for c in cats]
    metas = [float(metas_cat.get(c) or 0.0) for c in cats]
    cores_real = ["#ef4444" if r > m else "#22c55e" for r, m in zip(reais, metas)]
    fig = go.Figure()
    fig.add_trace(go.Bar(
        name="Meta Mensal",
        y=cats,
        x=metas,
        orientation="h",
        marker=dict(color="rgba(148,163,184,0.38)"),
        hovertemplate="<b>%{y}</b><br>Meta: R$ %{x:,.2f}<extra></extra>",
    ))
    fig.add_trace(go.Bar(
        name="Gasto Real",
        y=cats,
        x=reais,
        orientation="h",
        marker=dict(color=cores_real),
        hovertemplate="<b>%{y}</b><br>Real: R$ %{x:,.2f}<extra></extra>",
    ))
    lay = _layout_escuro("Orçamento Mensal: Gasto Real vs Meta", max(300, 42 * len(cats) + 90))
    lay["barmode"] = "group"
    lay["margin"] = dict(l=10, r=24, t=44, b=40)
    lay["xaxis"] = dict(showgrid=True, gridcolor="rgba(148,163,184,0.14)", tickprefix="R$ ")
    lay["legend"] = dict(orientation="h", y=-0.18, font=dict(size=11, color="#cbd5e1"))
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig