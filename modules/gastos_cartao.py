"""Módulo de detalhamento de gastos do cartão de crédito (Open Finance Pluggy) e despesas manuais/Pix."""

from __future__ import annotations

import calendar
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
    "Alimentação & Mercado": "#2ee86c",
    "Restaurantes & Delivery": "#fb923c",
    "Transporte & Combustível": "#28c4ff",
    "Lazer & Entretenimento": "#b366ff",
    "Assinaturas & Streaming": "#f472b6",
    "Saúde & Farmácia": "#f87171",
    "Moradia & Contas": "#facc15",
    "Compras & Vestuário": "#7c83ff",
    "Educação": "#14cbb8",
    "Viagens & Hospedagem": "#22d3ee",
    "Serviços & Taxas": "#7c90a6",
    "Outros": "#9fb3c8",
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
    "Pix": "#2ee86c",
    "Débito": "#0ec5f2",
    "Boleto": "#fbbf24",
    "Dinheiro": "#a855f7",
    "Outro": "#9fb3c8",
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
    "btg pactual",
)

_PALAVRAS_PIX_PROPRIO = (
    "mesma titularidade", "propria conta", "conta propria", "para mim mesmo",
    "si mesmo", "entre contas", "mesmo cpf", "mesmo titular",
    "transferencia mesma", "pix propria", "auto transferencia",
)

_PALAVRAS_PIX_CARTAO = (
    "pix no credito", "pix credito", "pix parcelado", "pix com cartao",
    "pix c/ cartao", "pix via cartao", "pix cartao", "parcelamento pix",
    "pix no cartao", "pix cc ", "pix - credito", "mp *pix", "picpay *pix",
)


def _norm(txt: str) -> str:
    s = unicodedata.normalize("NFKD", str(txt or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s.lower()).strip()


def _limpar_digitos(s: str) -> str:
    return re.sub(r"\D+", "", str(s or ""))


def _nomes_parecem_mesma_pessoa(nome_ref: str, texto_alvo: str) -> bool:
    """Detecta correspondência de nome completo ou truncado (ex: 'THIAGO SIQUEIR...')."""
    nr = re.sub(r"[^a-z\s]", " ", _norm(nome_ref)).strip()
    ta = re.sub(r"[^a-z\s]", " ", _norm(texto_alvo)).strip()
    if not nr or not ta:
        return False
    stop = {"da", "de", "do", "das", "dos", "e", "sr", "sra"}
    toks_ref = [t for t in nr.split() if len(t) >= 2 and t not in stop]
    toks_alvo = [t for t in ta.split() if len(t) >= 2 and t not in stop]
    if not toks_ref or not toks_alvo:
        return False
    if len(toks_ref) == 1:
        return toks_ref[0] in toks_alvo
    if nr in ta:
        return True
    # Primeiro nome exato + segundo token (ou prefixo truncado >= 4 chars) presente no alvo
    p_ref = toks_ref[0]
    if p_ref not in toks_alvo:
        return False
    sobrenomes = toks_ref[1:]
    for sb in sobrenomes:
        if any(ta_t == sb or (len(ta_t) >= 4 and sb.startswith(ta_t)) or (len(sb) >= 4 and ta_t.startswith(sb)) for ta_t in toks_alvo if ta_t != p_ref):
            return True
    return False


def _somar_meses(ano: int, mes: int, delta: int) -> tuple[int, int]:
    total = (ano * 12 + (mes - 1)) + int(delta)
    return total // 12, (total % 12) + 1


def calcular_competencia_fatura(
    data_iso: str,
    dia_virada: int,
    dia_venc: int = 0,
) -> tuple[str, str]:
    """Calcula (YYYY-MM, YYYY-MM-DD vencimento) da fatura dado o dia de virada e vencimento.

    Exemplo: virada=7, venc=14:
      - 07/11/2026 .. 06/12/2026 -> ('2026-12', '2026-12-14')
      - 07/12/2026 .. 06/01/2027 -> ('2027-01', '2027-01-14')
    Exemplo: virada=28, venc=5 (vence no mês seguinte ao fechamento):
      - 28/10/2026 .. 27/11/2026 -> ('2026-12', '2026-12-05')
    """
    s = str(data_iso or "").strip()[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s[:7], ""
    dv = int(dia_virada or 0)
    if dv <= 0:
        return s[:7], ""
    dv = max(1, min(31, dv))
    dvenc = max(0, min(31, int(dia_venc or 0)))
    ano, mes, dia = int(s[:4]), int(s[5:7]), int(s[8:10])
    # Se o vencimento é maior que a virada, vence no mesmo mês do fechamento (ex.: fecha 7, vence 14).
    # Caso contrário, vence no mês seguinte ao fechamento (ex.: fecha 28, vence 5).
    base_offset = 0 if (dvenc == 0 or dv < dvenc) else 1
    offset = base_offset + (1 if dia >= dv else 0)
    fa, fm = _somar_meses(ano, mes, offset)
    fat_ym = f"{fa:04d}-{fm:02d}"
    venc_s = ""
    if dvenc > 0:
        ult_dia = calendar.monthrange(fa, fm)[1]
        venc_s = f"{fa:04d}-{fm:02d}-{min(dvenc, ult_dia):02d}"
    return fat_ym, venc_s


def ciclo_fatura_texto(fat_ym: str, dia_virada: int, dia_venc: int = 0) -> tuple[str, str]:
    """Retorna (texto_ciclo 'DD/MM/AAAA a DD/MM/AAAA', data_venc 'DD/MM/AAAA') para a fatura YYYY-MM."""
    s = str(fat_ym or "").strip()
    dv = int(dia_virada or 0)
    if not re.match(r"^\d{4}-\d{2}$", s) or dv <= 0:
        return "", ""
    dv = max(1, min(31, dv))
    dvenc = max(0, min(31, int(dia_venc or 0)))
    fa, fm = int(s[:4]), int(s[5:7])
    # Mês de fechamento da fatura
    fech_off = 0 if (dvenc == 0 or dv < dvenc) else -1
    ca, cm = _somar_meses(fa, fm, fech_off)
    ia, im = _somar_meses(ca, cm, -1)
    d_ini = min(dv, calendar.monthrange(ia, im)[1])
    if dv <= 1:
        # Virada no dia 1: ciclo é o mês anterior inteiro
        d_fim = calendar.monthrange(ia, im)[1]
        fa_fim, fm_fim = ia, im
    else:
        d_fim = min(dv - 1, calendar.monthrange(ca, cm)[1])
        fa_fim, fm_fim = ca, cm
    ciclo = f"{d_ini:02d}/{im:02d}/{ia:04d} a {d_fim:02d}/{fm_fim:02d}/{fa_fim:04d}"
    venc_txt = ""
    if dvenc > 0:
        d_v = min(dvenc, calendar.monthrange(fa, fm)[1])
        venc_txt = f"{d_v:02d}/{fm:02d}/{fa:04d}"
    return ciclo, venc_txt


def chave_fatura_tx(
    tx: dict,
    dia_virada: int = 0,
    dia_venc: int = 0,
    modo: str = "auto",
) -> str:
    """Retorna a competência da fatura (YYYY-MM) respeitando virada manual ou Open Finance."""
    dv = int(dia_virada or 0)
    dt_ref = str(tx.get("bill_post_date") or tx.get("data") or "").strip()
    if modo == "virada" and dv > 0:
        return calcular_competencia_fatura(dt_ref, dv, dia_venc)[0]
    fat = str(tx.get("fatura") or "").strip()
    if re.match(r"^\d{4}-\d{2}$", fat):
        return fat
    if dv > 0:
        return calcular_competencia_fatura(dt_ref, dv, dia_venc)[0]
    return str(tx.get("data") or "")[:7]


def eh_pix_cartao_transacao(tx: dict) -> bool:
    pc_raw = tx.get("pix_cartao")
    if pc_raw is not None and pd.notna(pc_raw) and bool(pc_raw):
        return True
    desc_n = _norm(f"{tx.get('descricao', '')} {tx.get('obs', '')} {tx.get('pluggy_cat', '')}")
    if any(k in desc_n for k in _PALAVRAS_PIX_CARTAO):
        return True
    eh_cc = (str(tx.get("origem") or "") == "of_credit") or (str(tx.get("forma_pagamento") or "") == "Cartão de Crédito")
    if eh_cc and re.search(r"\bpix\b", desc_n):
        return True
    return False


def _extrair_trecho_destinatario_pix(texto: str) -> str:
    """Extrai apenas a parte da descrição referente ao favorecido/destinatário do Pix."""
    s = _norm(texto)
    # Se contiver ' de ... para ...', o favorecido é quem vem após 'para'
    m_para = re.search(r"\bpara\s+([^|\n]+)", s)
    if m_para:
        return m_para.group(1).strip()
    m_fav = re.search(r"\b(?:favorecido|destinatario|beneficiario)\s*[:\-]?\s*([^|\n]+)", s)
    if m_fav:
        return m_fav.group(1).strip()
    # Se contiver 'enviad[oa] por [nome]' ou 'de [nome]', remove esse trecho do pagador
    s_sem_pagador = re.sub(
        r"\b(?:enviad[oa]\s+por|remetente|pagador|de)\s*[:\-]?\s*[a-z0-9\s.*]{3,60}?(?=\s*(?:[|\-–—]|\b(?:para|a|em)\b)|$)",
        " ",
        s,
    )
    return s_sem_pagador.strip() or s


def eh_pix_proprio_transacao(tx: dict, meu_nome_cpf: str = "") -> bool:
    desc_full = f"{tx.get('descricao', '')} {tx.get('obs', '')}"
    desc_n = _norm(desc_full)
    if any(k in desc_n for k in _PALAVRAS_PIX_PROPRIO):
        return True

    # Se a descrição indicar pagamento ou outro destinatário explícito (ex.: IVAN, Mart Minas, etc.), não é próprio
    if re.search(r"\b(?:pagamento efetuado|boleto|fatura|compra|mercado)\b", desc_n):
        return False

    cfg_raw = str(meu_nome_cpf or "").strip()
    if cfg_raw:
        trecho_alvo = _extrair_trecho_destinatario_pix(desc_full)
        desc_digs = _limpar_digitos(trecho_alvo)
        for parte in re.split(r"[,;|\n]+", cfg_raw):
            p = parte.strip()
            if not p:
                continue
            digs = _limpar_digitos(p)
            if len(digs) >= 6 and digs in desc_digs:
                return True
            # Só considera match se o nome do titular aparecer como DESTINATÁRIO (e não remetente da conta)
            if _nomes_parecem_mesma_pessoa(p, trecho_alvo):
                # Se na string houver ' de [meu_nome]' e nenhum 'para [meu_nome]', foi apenas você quem enviou
                m_de = re.search(r"\bde\s+([a-z\s]{3,60})", desc_n)
                if m_de and _nomes_parecem_mesma_pessoa(p, m_de.group(1)):
                    m_para = re.search(r"\bpara\s+([a-z\s]{3,60})", desc_n)
                    if m_para and not _nomes_parecem_mesma_pessoa(p, m_para.group(1)):
                        return False
                return True
    pp_flag = tx.get("pix_proprio")
    if pp_flag is None or not pd.notna(pp_flag) or not bool(pp_flag):
        return False
    pp_raw = tx.get("pix_proprio_v")
    try:
        pp_v = int(float(pp_raw)) if (pp_raw is not None and pd.notna(pp_raw)) else 0
    except (TypeError, ValueError):
        pp_v = 0
    return pp_v >= 2


def eh_pix_transacao(tx: dict) -> bool:
    forma = str(tx.get("forma_pagamento") or "")
    if forma == "Pix":
        return True
    if eh_pix_cartao_transacao(tx):
        return True
    desc_n = _norm(tx.get("descricao", ""))
    return bool(re.search(r"\bpix\b", desc_n)) and forma not in ("Boleto", "Cartão de Crédito")


_RE_BOLETO_DESC = re.compile(
    r"\b(?:boleto|boletos|titulo|titulos|darf|das|fgts|iptu|ipva|gru|convenio|inss|gps|gnre"
    r"|pagamento\s+efetuado|pagamento\s+de\s+contas?|pagamento\s+contas?|pagamento\s+de\s+tributos?"
    r"|pagamento\s+tributos?|pagto\s+efetuado|pagto\s+contas?|pagto\s+titulos?"
    r"|pag\s+tit|pag\s+boleto|pagto\s+boleto|pag\s+contas?"
    r"|debito\s+automatico|deb\s+autom|deb\s+aut)\b"
)
_RE_BOLETO_CAT = re.compile(r"\b(?:boleto|boletos|bank\s+slip|bill\s+payment|pagamento\s+de\s+conta)\b")
_PALAVRAS_PAG_FATURA_BANK = (
    "pagamento de fatura", "pagamento fatura", "pagto fatura", "pagto de fatura",
    "debito automatico fatura", "credit card payment", "fatura paga",
    "pagamento cartao", "fatura cartao", "cartao de credito",
)


def eh_boleto_transacao(tx: dict) -> bool:
    if eh_pix_transacao(tx):
        return False
    forma = str(tx.get("forma_pagamento") or "")
    if forma == "Boleto":
        return True
    if str(tx.get("origem") or "") == "of_credit" or forma == "Cartão de Crédito":
        return False
    desc_n = _norm(f"{tx.get('descricao', '')} {tx.get('obs', '')}")
    if any(p in desc_n for p in _PALAVRAS_PAG_FATURA_BANK):
        return False
    cat_n = _norm(tx.get("pluggy_cat", ""))
    return bool(_RE_BOLETO_DESC.search(desc_n) or _RE_BOLETO_CAT.search(cat_n))


def fmt_brl(val: float, casas: int = 2) -> str:
    s = f"{float(val or 0.0):,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _parse_data_iso(val) -> str:
    s = str(val or "").strip()
    if not s:
        return datetime.now(BRT).strftime("%Y-%m-%d")
    # Timestamps ISO com fuso (ex.: UTC 'Z' do Pluggy) devem ser convertidos para BRT (GMT-3)
    if re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", s) and (s.endswith("Z") or re.search(r"[+-]\d{2}:?\d{2}$", s)):
        try:
            iso_norm = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt_tz = datetime.fromisoformat(iso_norm)
            return dt_tz.astimezone(BRT).strftime("%Y-%m-%d")
        except Exception:
            pass
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    try:
        dt = pd.to_datetime(s, errors="coerce")
        if pd.notna(dt):
            return dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    return datetime.now(BRT).strftime("%Y-%m-%d")


def normalizar_categorias_custom(raw) -> list[dict]:
    """Normaliza a lista de categorias personalizadas do usuário: [{nome, cor, icone}]."""
    if not isinstance(raw, list):
        return []
    padrao_norm = {_norm(c) for c in CATEGORIAS_GASTOS}
    vistos: set[str] = set()
    res: list[dict] = []
    for item in raw:
        if isinstance(item, str):
            nome = item.strip()[:40]
            cor = "#38bdf8"
            icone = "🏷️"
        elif isinstance(item, dict):
            nome = str(item.get("nome") or "").strip()[:40]
            cor_r = str(item.get("cor") or "#38bdf8").strip()
            cor = cor_r if re.match(r"^#[0-9a-fA-F]{6}$", cor_r) else "#38bdf8"
            icone = str(item.get("icone") or "🏷️").strip()[:4] or "🏷️"
        else:
            continue
        nm_n = _norm(nome)
        if not nome or not nm_n or nm_n in padrao_norm or nm_n in vistos:
            continue
        vistos.add(nm_n)
        res.append({"nome": nome, "cor": cor, "icone": icone})
    return res


def _extrair_nomes_cats_extra(cats_extra) -> set[str]:
    if not cats_extra:
        return set()
    nomes: set[str] = set()
    for it in cats_extra:
        if isinstance(it, dict):
            nm = str(it.get("nome") or "").strip()
        else:
            nm = str(it or "").strip()
        if nm:
            nomes.add(nm)
    return nomes


def todas_categorias(custom_cats=None) -> list[str]:
    """Lista completa de categorias: padrão + personalizadas (posicionadas antes de 'Outros')."""
    extras = [c["nome"] for c in normalizar_categorias_custom(custom_cats)]
    if not extras:
        return list(CATEGORIAS_GASTOS)
    base = [c for c in CATEGORIAS_GASTOS if c != "Outros"]
    return base + extras + ["Outros"]


def mapa_cores_categorias(custom_cats=None) -> dict[str, str]:
    mapa = dict(CORES_CATEGORIAS)
    for c in normalizar_categorias_custom(custom_cats):
        mapa[c["nome"]] = c["cor"]
    return mapa


def mapa_icones_categorias(custom_cats=None) -> dict[str, str]:
    mapa = dict(ICONES_CATEGORIAS)
    for c in normalizar_categorias_custom(custom_cats):
        mapa[c["nome"]] = c["icone"]
    return mapa


def categorizar_gasto(
    descricao: str,
    pluggy_cat: str = "",
    regras_custom: dict[str, str] | None = None,
    cats_extra=None,
) -> str:
    """Classifica um gasto em categoria PT-BR (regras do usuário > palavras-chave > Pluggy)."""
    validas = set(CATEGORIAS_GASTOS) | _extrair_nomes_cats_extra(cats_extra)
    desc_n = _norm(descricao)
    if regras_custom and desc_n:
        for padrao, cat in regras_custom.items():
            pn = _norm(padrao)
            if pn and pn in desc_n and cat in validas:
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


def normalizar_transacao(tx: dict, cats_extra=None) -> dict | None:
    """Normaliza e valida um registro de transação para persistência compacta."""
    if not isinstance(tx, dict):
        return None
    try:
        valor = round(abs(float(tx.get("valor") or 0.0)), 2)
    except (TypeError, ValueError):
        valor = 0.0
    if valor <= 0.0:
        return None
    validas = set(CATEGORIAS_GASTOS) | _extrair_nomes_cats_extra(cats_extra)
    cat = str(tx.get("categoria") or "Outros").strip()
    if cat not in validas:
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
    fat_s = str(tx.get("fatura") or "").strip()
    if re.match(r"^\d{4}-\d{2}$", fat_s):
        out["fatura"] = fat_s
    fat_v = str(tx.get("fatura_venc") or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", fat_v):
        out["fatura_venc"] = fat_v
    if tx.get("fatura_id"):
        out["fatura_id"] = str(tx["fatura_id"]).strip()[:40]
    bpd = str(tx.get("bill_post_date") or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", bpd):
        out["bill_post_date"] = bpd
    if str(tx.get("status") or "").upper().strip() == "PENDING":
        out["status"] = "PENDING"
    fat_orig = str(tx.get("fatura_orig") or "").strip().lower()
    if fat_orig in ("bill", "forecast"):
        out["fatura_orig"] = fat_orig
    try:
        sinal_v = int(tx.get("sinal") or 1)
    except (TypeError, ValueError):
        sinal_v = 1
    if sinal_v < 0:
        out["sinal"] = -1
    if bool(tx.get("pix_proprio")):
        out["pix_proprio"] = True
        try:
            pp_v = int(tx.get("pix_proprio_v") or 0)
        except (TypeError, ValueError):
            pp_v = 0
        if pp_v >= 2:
            out["pix_proprio_v"] = pp_v
    if bool(tx.get("pix_cartao")):
        out["pix_cartao"] = True
    return out


def valor_efetivo_tx(tx: dict) -> float:
    """Retorna valor com sinal: débitos positivos e estornos/créditos na fatura negativos (seguro contra NaN)."""
    try:
        v_raw = float(tx.get("valor"))
        v = 0.0 if v_raw != v_raw else abs(v_raw)
    except (TypeError, ValueError):
        v = 0.0
    s_raw = tx.get("sinal")
    if s_raw is None or (isinstance(s_raw, float) and s_raw != s_raw):
        return v
    try:
        s_num = float(s_raw)
        if s_num != s_num:
            return v
        return -v if s_num < 0 else v
    except (TypeError, ValueError):
        return v


_RE_PARC_ONLY = re.compile(r"^\s*(\d{1,2})\s*/\s*(\d{1,2})\s*$")
_RE_DESC_PARC_TRAIL = re.compile(r"(?:\s*[-–·]?\s*(?:parc(?:ela)?\.?\s*)?)(\d{1,2})\s*/\s*(\d{1,2})\s*$", re.IGNORECASE)


def consolidar_antecipacoes_df(
    df: pd.DataFrame,
    dia_virada: int = 0,
    dia_venc: int = 0,
    modo_fatura: str = "auto",
) -> pd.DataFrame:
    """Agrupa 2+ parcelas do mesmo estabelecimento/cartão na mesma fatura (antecipação) em 1 linha."""
    if df is None or df.empty or len(df) < 2:
        return df
    recs = df.to_dict("records")
    grupos: dict[tuple, list[tuple[int, int, int, str, dict]]] = {}
    for idx, r in enumerate(recs):
        eh_cc = (r.get("origem") == "of_credit") or (r.get("forma_pagamento") == "Cartão de Crédito")
        if not eh_cc:
            continue
        desc_s = str(r.get("descricao") or "").strip()
        parc_s = str(r.get("parcela") or "").strip()
        if parc_s in ("None", "nan"):
            parc_s = ""
        m_p = _RE_PARC_ONLY.match(parc_s)
        m_d = _RE_DESC_PARC_TRAIL.search(desc_s)
        if m_p:
            p_num, p_tot = int(m_p.group(1)), int(m_p.group(2))
        elif m_d:
            p_num, p_tot = int(m_d.group(1)), int(m_d.group(2))
        else:
            continue
        if p_tot < 2 or p_num < 1 or p_num > p_tot:
            continue
        base_desc = _RE_DESC_PARC_TRAIL.sub("", desc_s).strip(" -–·") or desc_s
        base_norm = _norm(base_desc)
        if not base_norm:
            continue
        fk = chave_fatura_tx(r, dia_virada=dia_virada, dia_venc=dia_venc, modo=modo_fatura)
        sinal_k = -1 if valor_efetivo_tx(r) < 0 else 1
        conta_k = str(r.get("conta") or "").strip()
        gk = (fk, conta_k, sinal_k, base_norm, p_tot)
        grupos.setdefault(gk, []).append((idx, p_num, p_tot, base_desc, r))

    grupos_validos: dict[int, tuple[tuple, list[tuple[int, int, int, str, dict]]]] = {}
    indices_remover: set[int] = set()
    for gk, itens in grupos.items():
        if len(itens) < 2:
            continue
        nums_dist = sorted({it[1] for it in itens})
        if len(nums_dist) < 2:
            continue
        first_idx = min(it[0] for it in itens)
        grupos_validos[first_idx] = (gk, itens)
        for it in itens:
            if it[0] != first_idx:
                indices_remover.add(it[0])

    if not grupos_validos:
        return df

    novos_recs: list[dict] = []
    for idx, r in enumerate(recs):
        if idx in indices_remover:
            continue
        row_out = dict(r)
        if idx in grupos_validos:
            gk, itens = grupos_validos[idx]
            p_tot = gk[4]
            base_desc = itens[0][3]
            nums_ord = sorted({it[1] for it in itens})
            qtd_p = len(itens)
            if nums_ord == list(range(nums_ord[0], nums_ord[-1] + 1)):
                faixa_txt = f"{nums_ord[0]} a {nums_ord[-1]}/{p_tot}"
                parc_lbl = f"Antec. {qtd_p}x ({nums_ord[0]}–{nums_ord[-1]}/{p_tot})"
            else:
                amostra = ", ".join(str(x) for x in nums_ord[:4]) + ("…" if len(nums_ord) > 4 else "")
                faixa_txt = f"{amostra}/{p_tot}"
                parc_lbl = f"Antec. {qtd_p}x (/{p_tot})"
            sub_rows = [it[4] for it in itens]
            # Categoria predominante (por valor)
            soma_por_cat: dict[str, float] = {}
            for sr in sub_rows:
                c_sr = str(sr.get("categoria") or "Outros")
                soma_por_cat[c_sr] = soma_por_cat.get(c_sr, 0.0) + float(sr.get("valor") or 0.0)
            cat_dom = max(soma_por_cat.items(), key=lambda kv: kv[1])[0]
            row_out["descricao"] = f"{base_desc} (Antecipação · {qtd_p} parcelas: {faixa_txt})"
            row_out["valor"] = round(sum(float(sr.get("valor") or 0.0) for sr in sub_rows), 2)
            row_out["parcela"] = parc_lbl
            row_out["categoria"] = cat_dom
            row_out["data"] = max(str(sr.get("data") or "") for sr in sub_rows)
            row_out["ignorar"] = all(bool(sr.get("ignorar")) for sr in sub_rows)
            row_out["obs"] = f"Antecipação de {qtd_p} parcelas ({faixa_txt})"
            if any(str(sr.get("status") or "").upper() == "PENDING" for sr in sub_rows):
                row_out["status"] = "PENDING"
            row_out["_ids_grupo"] = [str(sr["id"]) for sr in sub_rows]
            row_out["_antecipacao_qtd"] = qtd_p
        novos_recs.append(row_out)

    return pd.DataFrame(novos_recs)


def normalizar_lista_transacoes(raw, cats_extra=None) -> list[dict]:
    if not isinstance(raw, list):
        return []
    vistos: set[str] = set()
    res: list[dict] = []
    for item in raw:
        n = normalizar_transacao(item, cats_extra=cats_extra)
        if n and n["id"] not in vistos:
            vistos.add(n["id"])
            res.append(n)
    res.sort(key=lambda x: (x["data"], x["id"]), reverse=True)
    return res


def normalizar_recorrente(rec: dict, cats_extra=None) -> dict | None:
    if not isinstance(rec, dict):
        return None
    try:
        valor = round(abs(float(rec.get("valor") or 0.0)), 2)
    except (TypeError, ValueError):
        valor = 0.0
    desc = str(rec.get("descricao") or "").strip()[:100]
    if valor <= 0.0 or not desc:
        return None
    validas = set(CATEGORIAS_GASTOS) | _extrair_nomes_cats_extra(cats_extra)
    cat = str(rec.get("categoria") or "Outros").strip()
    if cat not in validas:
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


def normalizar_lista_recorrentes(raw, cats_extra=None) -> list[dict]:
    if not isinstance(raw, list):
        return []
    res: list[dict] = []
    vistos: set[str] = set()
    for item in raw:
        n = normalizar_recorrente(item, cats_extra=cats_extra)
        if n and n["id"] not in vistos:
            vistos.add(n["id"])
            res.append(n)
    res.sort(key=lambda x: (not x["ativa"], x["dia_venc"], x["descricao"].lower()))
    return res


def aplicar_recorrentes_no_mes(
    transacoes: list[dict],
    recorrentes: list[dict],
    ym: str,
    cats_extra=None,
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
        }, cats_extra=cats_extra)
        if tx:
            novas.append(tx)
            n_add += 1
    return normalizar_lista_transacoes(novas, cats_extra=cats_extra), n_add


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


def _buscar_identidade_item_pluggy(headers: dict, item_id: str) -> tuple[str, str]:
    """Obtém (nome_completo, cpf_digitos) do titular via Pluggy /identity (best-effort)."""
    try:
        r = requests.get(f"https://api.pluggy.ai/identity?itemId={item_id}", headers=headers, timeout=10)
        if r.status_code != 200:
            return "", ""
        js = r.json() or {}
        nome = str(js.get("fullName") or js.get("name") or "").strip()
        doc = _limpar_digitos(js.get("document") or "")
        return nome, doc
    except Exception:
        return "", ""


def _buscar_faturas_conta_pluggy(
    headers: dict,
    acc_id: str,
    nm_conta: str = "",
) -> tuple[dict[str, tuple[str, str]], list[dict]]:
    """Retorna (mapa billId -> (YYYY-MM, YYYY-MM-DD vencimento), lista oficial de faturas)."""
    mapa: dict[str, tuple[str, str]] = {}
    lista: list[dict] = []
    try:
        vistos: set[str] = set()
        for pg in range(1, 6):
            url = f"https://api.pluggy.ai/bills?accountId={acc_id}&pageSize=500&page={pg}"
            r = requests.get(url, headers=headers, timeout=14)
            if r.status_code != 200:
                break
            js = r.json() or {}
            res = js.get("results") or []
            if not res:
                break
            for b in res:
                bid = str(b.get("id") or "").strip()
                if bid and bid in vistos:
                    continue
                if bid:
                    vistos.add(bid)
                due_raw = str(b.get("dueDate") or "").strip()
                close_raw = str(b.get("billClosingDate") or "").strip()
                due_s = _parse_data_iso(due_raw) if re.match(r"^\d{4}-\d{2}-\d{2}", due_raw) else ""
                close_s = _parse_data_iso(close_raw) if re.match(r"^\d{4}-\d{2}-\d{2}", close_raw) else ""
                if bid and due_s:
                    mapa[bid] = (due_s[:7], due_s)
                try:
                    tot_b = round(float(b.get("totalAmount") or 0.0), 2)
                except (TypeError, ValueError):
                    tot_b = 0.0
                enc_b = 0.0
                fcharges = b.get("financeCharges") or []
                if isinstance(fcharges, list):
                    for fc in fcharges:
                        if isinstance(fc, dict):
                            try:
                                enc_b += float(fc.get("amount") or 0.0)
                            except (TypeError, ValueError):
                                pass
                if due_s:
                    lista.append({
                        "id": bid[:40],
                        "fatura": due_s[:7],
                        "fatura_venc": due_s,
                        "fatura_fech": close_s,
                        "total": tot_b,
                        "encargos": round(enc_b, 2),
                        "conta": nm_conta[:60],
                    })
            tot_pg = int(js.get("totalPages") or 1)
            if pg >= tot_pg:
                break
    except Exception:
        pass
    return mapa, lista


def _detectar_pix_proprio_raw(raw: dict, desc_n: str, owner_nome: str, owner_doc: str) -> bool:
    if any(k in desc_n for k in _PALAVRAS_PIX_PROPRIO):
        return True
    pay_data = raw.get("paymentData") or {}
    payer = pay_data.get("payer") or {}
    receiver = pay_data.get("receiver") or {}
    p_doc = _limpar_digitos((payer.get("documentNumber") or {}).get("value") or "")
    r_doc = _limpar_digitos((receiver.get("documentNumber") or {}).get("value") or "")
    p_nome = str(payer.get("name") or "").strip()
    r_nome = str(receiver.get("name") or "").strip()

    # Comparação exata por CPF/CNPJ entre pagador e recebedor (ignora mascarados/fictícios)
    if len(p_doc) >= 11 and len(set(p_doc)) > 1 and p_doc == r_doc:
        return True
    if len(owner_doc) >= 11 and len(set(owner_doc)) > 1 and owner_doc == r_doc:
        return True
    if p_nome and r_nome and _nomes_parecem_mesma_pessoa(p_nome, r_nome):
        return True
    if owner_nome and r_nome and _nomes_parecem_mesma_pessoa(owner_nome, r_nome):
        return True

    # Na descrição textual, avalia apenas o trecho do destinatário (evita falso-positivo com o nome do pagador)
    if owner_nome:
        trecho_dest = _extrair_trecho_destinatario_pix(desc_n)
        if _nomes_parecem_mesma_pessoa(owner_nome, trecho_dest):
            m_de = re.search(r"\bde\s+([a-z\s]{3,60})", desc_n)
            if m_de and _nomes_parecem_mesma_pessoa(owner_nome, m_de.group(1)):
                m_para = re.search(r"\bpara\s+([a-z\s]{3,60})", desc_n)
                if m_para and not _nomes_parecem_mesma_pessoa(owner_nome, m_para.group(1)):
                    return False
            return True
    return False


def buscar_transacoes_cartao_pluggy(
    api_key: str,
    item_ids: list[str],
    dias_atras: int = 180,
    incluir_bank_saidas: bool = False,
    apelidos_por_item: dict[str, str] | None = None,
    regras_custom: dict[str, str] | None = None,
    meu_nome_cpf: str = "",
) -> dict:
    """Busca transações de cartões (CREDIT) e opcionalmente saídas/Pix (BANK) via Pluggy."""
    headers = {"X-API-KEY": api_key}
    hoje = datetime.now(BRT).date()
    dt_from = (hoje - timedelta(days=max(7, int(dias_atras or 180)))).strftime("%Y-%m-%d")
    dt_to = (hoje + timedelta(days=2)).strftime("%Y-%m-%d")
    apelidos = {str(k).strip().lower(): str(v).strip() for k, v in (apelidos_por_item or {}).items()}

    transacoes: list[dict] = []
    contas_resumo: list[dict] = []
    faturas_of: list[dict] = []
    erros: list[str] = []
    total_faturas = 0.0
    titular_detectado = ""

    tipos_consulta = ("CREDIT", "BANK") if incluir_bank_saidas else ("CREDIT",)

    for it_id in item_ids:
        it_low = str(it_id or "").strip().lower()
        if not it_low:
            continue
        apelido = apelidos.get(it_low, "")
        owner_nome, owner_doc = _buscar_identidade_item_pluggy(headers, it_low)
        if owner_nome and not titular_detectado:
            titular_detectado = owner_nome
        if not owner_nome and meu_nome_cpf:
            owner_nome = str(meu_nome_cpf).strip()
        if not owner_doc and meu_nome_cpf:
            digs_cfg = _limpar_digitos(meu_nome_cpf)
            if len(digs_cfg) >= 11:
                owner_doc = digs_cfg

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
                if acc_type == "CREDIT":
                    bills_map, bills_lista = _buscar_faturas_conta_pluggy(headers, acc_id, nm_conta)
                    if bills_lista:
                        faturas_of.extend(bills_lista)
                else:
                    bills_map = {}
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
                    op_type = str(raw.get("operationType") or "").upper().strip()
                    pay_data_raw = raw.get("paymentData") or {}
                    pay_method = str(pay_data_raw.get("paymentMethod") or "").upper().strip()
                    boleto_meta = pay_data_raw.get("boletoMetadata") or {}
                    eh_pix_api = (op_type == "PIX") or (pay_method == "PIX") or bool(re.search(r"\bpix\b", desc_n))
                    eh_boleto_api = (
                        op_type != "PAGAMENTO_FATURA"
                        and "FATURA" not in op_type
                        and not any(p in desc_n for p in _PALAVRAS_PAG_FATURA_BANK)
                        and (
                            ("BOLETO" in op_type)
                            or ("BOLETO" in pay_method)
                            or ("CONVENIO" in op_type)
                            or ("ARRECADACAO" in op_type)
                            or ("PAGAMENTO_TITULO" in op_type)
                            or ("PAGAMENTO_CONTA" in op_type)
                            or ("PAGAMENTO_CONVENIO" in op_type)
                            or ("PAGAMENTO_TRIBUTO" in op_type)
                            or bool(boleto_meta.get("digitableLine") or boleto_meta.get("barcode") or boleto_meta.get("baseAmount"))
                        )
                    )

                    if acc_type == "CREDIT":
                        eh_pag = (
                            (op_type == "PAGAMENTO_FATURA")
                            or ("credit card payment" in _norm(pluggy_cat))
                            or any(p in desc_n for p in _PALAVRAS_PAG_FATURA)
                        )
                        eh_estorno = (not eh_pag) and ((tx_type == "CREDIT") or (amt_raw < 0))
                        meta_cc = raw.get("creditCardMetadata") or {}
                        inst_n = meta_cc.get("installmentNumber")
                        inst_t = meta_cc.get("totalInstallments")
                        parcela_s = f"{int(inst_n)}/{int(inst_t)}" if (inst_n and inst_t and int(inst_t) > 1) else ""
                        bill_id = str(meta_cc.get("billId") or "").strip()
                        bill_ym, bill_due = bills_map.get(bill_id, ("", ""))
                        fat_orig = "bill" if bill_ym else ""
                        if not bill_ym:
                            bf_raw = str(meta_cc.get("billForecastDate") or "").strip()
                            if re.match(r"^\d{4}-\d{2}", bf_raw):
                                bill_ym = bf_raw[:7]
                                fat_orig = "forecast"
                                if re.match(r"^\d{4}-\d{2}-\d{2}", bf_raw):
                                    bill_due = _parse_data_iso(bf_raw)
                        if not bill_ym:
                            bill_date_raw = str(meta_cc.get("billDate") or "").strip()
                            if re.match(r"^\d{4}-\d{2}", bill_date_raw):
                                bill_ym = bill_date_raw[:7]
                                fat_orig = "forecast"
                                if re.match(r"^\d{4}-\d{2}-\d{2}", bill_date_raw):
                                    bill_due = _parse_data_iso(bill_date_raw)
                        bpd_raw = str(meta_cc.get("billPostDate") or "").strip()
                        bill_post_date = _parse_data_iso(bpd_raw) if re.match(r"^\d{4}-\d{2}-\d{2}", bpd_raw) else ""
                        tx_status = str(raw.get("status") or "").upper().strip()
                        eh_pix_cc = bool(eh_pix_api or any(k in desc_n for k in _PALAVRAS_PIX_CARTAO))
                        eh_pix_self = bool(eh_pix_cc and _detectar_pix_proprio_raw(raw, desc_n, owner_nome, owner_doc))
                        tx_norm = normalizar_transacao({
                            "id": f"of_{raw_id}",
                            "data": dt_s,
                            "descricao": desc,
                            "valor": abs(amt_raw),
                            "sinal": -1 if eh_estorno else 1,
                            "categoria": categorizar_gasto(f"{desc} {desc_raw}", pluggy_cat, regras_custom),
                            "forma_pagamento": "Cartão de Crédito",
                            "conta": nm_conta,
                            "origem": "of_credit",
                            "ignorar": bool(eh_pag),
                            "parcela": parcela_s,
                            "pluggy_cat": pluggy_cat,
                            "obs": "Pagamento de fatura" if eh_pag else ("Estorno/Crédito na fatura" if eh_estorno else ""),
                            "fatura": bill_ym,
                            "fatura_venc": bill_due,
                            "fatura_id": bill_id,
                            "bill_post_date": bill_post_date,
                            "status": tx_status,
                            "fatura_orig": fat_orig,
                            "pix_cartao": eh_pix_cc,
                            "pix_proprio": eh_pix_self,
                            "pix_proprio_v": 2 if eh_pix_self else 0,
                        })
                        if tx_norm:
                            transacoes.append(tx_norm)
                    else:
                        # BANK: apenas saídas (DEBIT) que não sejam fatura de cartão nem investimentos
                        if tx_type != "DEBIT" and amt_raw >= 0:
                            continue
                        eh_pix_cc_bank = any(k in desc_n for k in _PALAVRAS_PIX_CARTAO)
                        if (not eh_pix_cc_bank) and (not eh_boleto_api) and any(k in desc_n for k in _PALAVRAS_SKIP_BANK):
                            continue
                        if eh_pix_api or eh_pix_cc_bank:
                            forma = "Pix"
                        elif eh_boleto_api or (
                            not any(p in desc_n for p in _PALAVRAS_PAG_FATURA_BANK)
                            and bool(_RE_BOLETO_DESC.search(desc_n) or _RE_BOLETO_CAT.search(_norm(pluggy_cat)))
                        ):
                            forma = "Boleto"
                        else:
                            forma = "Débito"
                        eh_pix_self = bool(forma == "Pix" and _detectar_pix_proprio_raw(raw, desc_n, owner_nome, owner_doc))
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
                            "obs": op_type[:60] if op_type else "",
                            "pix_proprio": eh_pix_self,
                            "pix_proprio_v": 2 if eh_pix_self else 0,
                            "pix_cartao": eh_pix_cc_bank,
                        })
                        if tx_norm:
                            transacoes.append(tx_norm)

    return {
        "transacoes": transacoes,
        "contas": contas_resumo,
        "faturas_of": faturas_of,
        "total_faturas": round(total_faturas, 2),
        "titular_nome": titular_detectado,
        "erros": erros,
    }


def mesclar_transacoes_of(
    atuais: list[dict],
    novas: list[dict],
    regras_custom: dict[str, str] | None = None,
    cats_extra=None,
) -> tuple[list[dict], int, int]:
    """Mescla transações do Open Finance preservando edições manuais do usuário."""
    mapa = {t["id"]: dict(t) for t in normalizar_lista_transacoes(atuais, cats_extra=cats_extra)}
    n_add = 0
    n_upd = 0
    for tx in novas:
        tn = normalizar_transacao(tx, cats_extra=cats_extra)
        if not tn:
            continue
        if tn["id"] in mapa:
            ex = mapa[tn["id"]]
            for campo_meta in ("fatura", "fatura_venc", "fatura_id", "bill_post_date", "fatura_orig"):
                if tn.get(campo_meta):
                    ex[campo_meta] = tn[campo_meta]
            if tn.get("status") == "PENDING":
                ex["status"] = "PENDING"
            else:
                ex.pop("status", None)
            if int(tn.get("sinal") or 1) < 0:
                ex["sinal"] = -1
            else:
                ex.pop("sinal", None)
            if tn.get("pix_proprio"):
                ex["pix_proprio"] = True
                if int(tn.get("pix_proprio_v") or 0) >= 2:
                    ex["pix_proprio_v"] = int(tn["pix_proprio_v"])
                else:
                    ex.pop("pix_proprio_v", None)
            else:
                ex.pop("pix_proprio", None)
                ex.pop("pix_proprio_v", None)
            if tn.get("pix_cartao"):
                ex["pix_cartao"] = True
            else:
                ex.pop("pix_cartao", None)
            if ex.get("editado"):
                # Preserva edição do usuário, atualiza apenas metadados auxiliares
                if tn.get("parcela") and not ex.get("parcela"):
                    ex["parcela"] = tn["parcela"]
                if tn.get("pluggy_cat") and not ex.get("pluggy_cat"):
                    ex["pluggy_cat"] = tn["pluggy_cat"]
                continue
            ex["conta"] = tn["conta"] or ex.get("conta", "")
            # Reclassifica estornos antigos que tinham sido marcados como ignorados automaticamente
            if int(tn.get("sinal") or 1) < 0 and str(ex.get("obs") or "").startswith("Estorno/Cr"):
                ex["ignorar"] = False
                ex["obs"] = tn.get("obs", "Estorno/Crédito na fatura")
            elif tn.get("obs") == "Pagamento de fatura":
                ex["ignorar"] = True
                ex["obs"] = "Pagamento de fatura"
            # Atualiza data caso antes estivesse em UTC (diferença de 1 dia)
            if tn.get("data") and tn["data"] != ex.get("data"):
                ex["data"] = tn["data"]
            if tn.get("forma_pagamento") and tn["forma_pagamento"] != ex.get("forma_pagamento"):
                ex["forma_pagamento"] = tn["forma_pagamento"]
            if tn.get("parcela"):
                ex["parcela"] = tn["parcela"]
            if tn.get("pluggy_cat"):
                ex["pluggy_cat"] = tn["pluggy_cat"]
            if tn.get("origem") == "of_bank" and tn.get("obs"):
                ex["obs"] = tn["obs"]
            if regras_custom:
                ex["categoria"] = categorizar_gasto(ex["descricao"], ex.get("pluggy_cat", ""), regras_custom, cats_extra=cats_extra)
            n_upd += 1
        else:
            mapa[tn["id"]] = tn
            n_add += 1
    return normalizar_lista_transacoes(list(mapa.values()), cats_extra=cats_extra), n_add, n_upd


_CARD_DIVIDER_COR = "rgba(74, 144, 226, 0.36)"
_CARD_SLICE_BORDA = "rgba(10, 23, 44, 0.92)"


def _tem_bar_cornerradius() -> bool:
    cached = getattr(_tem_bar_cornerradius, "_val", None)
    if cached is not None:
        return cached
    try:
        go.Bar(marker=dict(cornerradius=4))
        ok = True
    except Exception:
        ok = False
    _tem_bar_cornerradius._val = ok
    return ok


def _tem_layout_barcornerradius() -> bool:
    cached = getattr(_tem_layout_barcornerradius, "_val", None)
    if cached is not None:
        return cached
    try:
        go.Layout(barcornerradius=4)
        ok = True
    except Exception:
        ok = False
    _tem_layout_barcornerradius._val = ok
    return ok


def _tem_treemap_cornerradius() -> bool:
    cached = getattr(_tem_treemap_cornerradius, "_val", None)
    if cached is not None:
        return cached
    try:
        go.Treemap(marker=dict(cornerradius=6))
        ok = True
    except Exception:
        ok = False
    _tem_treemap_cornerradius._val = ok
    return ok


def _cor_texto_contraste(hex_cor: str) -> str:
    h = str(hex_cor or "").strip().lstrip("#")
    if len(h) != 6:
        return "#f8fafc"
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return "#f8fafc"
    lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return "#081426" if lum >= 0.50 else "#f8fafc"


def _fmt_pct_compacto(p: float) -> str:
    if p >= 10.0:
        return f"{fmt_brl(p, 1)}%"
    if p >= 1.0:
        return f"{fmt_brl(p, 2)}%"
    return f"{fmt_brl(p, 1)}%"


def html_legenda_resumo_donut(
    labels: list[str],
    vals: list[float],
    cores: list[str] | None = None,
    max_com_pct: int = 2,
    max_itens: int = 5,
    mostrar_todos_pct: bool = False,
) -> str:
    total = sum(float(v or 0.0) for v in vals) or 1.0
    partes: list[str] = []
    for idx, (lbl, v) in enumerate(zip(labels[:max_itens], vals[:max_itens])):
        pct = float(v or 0.0) / total * 100.0
        txt = f"{lbl} {_fmt_pct_compacto(pct)}" if (mostrar_todos_pct or idx < max_com_pct) else str(lbl)
        if cores and idx < len(cores):
            dot = f"<span style='display:inline-block;width:7px;height:7px;border-radius:50%;background:{cores[idx]};margin-right:5px;vertical-align:middle;transform:translateY(-1px);'></span>"
        else:
            dot = ""
        partes.append(f"<span style='white-space:nowrap;'>{dot}{txt}</span>")
    sep = " <span style='color:#64748b;margin:0 4px;'>·</span> "
    return (
        "<div style='text-align:center;font-size:12.5px;line-height:1.55;color:#cbd5e1;"
        "padding:4px 8px 2px 8px;display:flex;flex-wrap:wrap;justify-content:center;align-items:center;'>"
        + sep.join(partes)
        + "</div>"
    )


def _layout_escuro(titulo: str = "", altura: int = 360) -> dict:
    return dict(
        title=dict(text=titulo, font=dict(size=16, color="#f8fafc"), x=0.01, y=0.97) if titulo else None,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#cbd5e1", size=12, family="Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"),
        height=altura,
        margin=dict(l=12, r=12, t=42 if titulo else 10, b=16),
        legend=dict(
            font=dict(size=11, color="#cbd5e1"),
            bgcolor="rgba(0,0,0,0)",
        ),
        hoverlabel=dict(
            bgcolor="#0b182c",
            bordercolor="rgba(74, 144, 226, 0.55)",
            font=dict(color="#f8fafc", size=12),
        ),
    )


def criar_fig_categorias_pizza(
    df: pd.DataFrame,
    modo: str = "rosca",
    mostrar_titulo: bool = True,
    mostrar_legenda: bool = True,
    altura: int = 315,
    cores_extra: dict[str, str] | None = None,
) -> go.Figure:
    pal_c = {**CORES_CATEGORIAS, **(cores_extra or {})}
    grp = df.groupby("categoria", as_index=False)["valor"].sum().sort_values("valor", ascending=False)
    labels = grp["categoria"].tolist()
    vals = grp["valor"].tolist()
    cores = [pal_c.get(c, "#9fb3c8") for c in labels]
    hole = 0.58 if modo == "rosca" else 0.0
    total = sum(vals)
    fig = go.Figure(go.Pie(
        labels=labels,
        values=vals,
        hole=hole,
        marker=dict(colors=cores, line=dict(color=_CARD_SLICE_BORDA, width=1.4)),
        textinfo="none" if modo == "rosca" else "percent",
        textposition="inside",
        insidetextfont=dict(color="#081426", size=11),
        hovertemplate="<b>%{label}</b><br>R$ %{value:,.2f} (%{percent})<extra></extra>",
        sort=False,
        direction="clockwise",
        rotation=0,
    ))
    lay = _layout_escuro("Distribuição por Categoria (%)" if mostrar_titulo else "", altura)
    lay["showlegend"] = bool(mostrar_legenda)
    if mostrar_legenda:
        lay["legend"] = dict(orientation="h", x=0.5, xanchor="center", y=-0.04, font=dict(size=11, color="#cbd5e1"))
    lay["margin"] = dict(l=12, r=12, t=42 if mostrar_titulo else 8, b=34 if mostrar_legenda else 8)
    if modo == "rosca":
        lay["annotations"] = [dict(
            text=f"<span style='font-size:13px;color:#cbd5e1;'>Total</span><br><b style='font-size:17px;color:#f8fafc;'>R$ {fmt_brl(total)}</b>",
            x=0.5, y=0.5, align="center", font=dict(size=14, color="#f8fafc"), showarrow=False,
        )]
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_categorias_barras(
    df: pd.DataFrame,
    mostrar_titulo: bool = True,
    altura_min: int = 360,
    cores_extra: dict[str, str] | None = None,
) -> go.Figure:
    pal_c = {**CORES_CATEGORIAS, **(cores_extra or {})}
    grp = df.groupby("categoria", as_index=False)["valor"].sum().sort_values("valor", ascending=True)
    total = float(grp["valor"].sum()) or 1.0
    max_v = float(grp["valor"].max()) if not grp.empty else 1.0
    pcts = (grp["valor"] / total * 100.0).tolist()
    cores = [pal_c.get(c, "#9fb3c8") for c in grp["categoria"]]
    textos = [f" R$ {fmt_brl(v)} ({fmt_brl(p, 1)}%)" for v, p in zip(grp["valor"], pcts)]
    marker_kw: dict = dict(color=cores, line=dict(width=0))
    if _tem_bar_cornerradius():
        marker_kw["cornerradius"] = 5
    fig = go.Figure(go.Bar(
        x=grp["valor"],
        y=grp["categoria"].tolist(),
        orientation="h",
        marker=marker_kw,
        text=textos,
        textposition="outside",
        cliponaxis=False,
        textfont=dict(color="#cbd5e1", size=11.5),
        hovertemplate="<b>%{y}</b><br>R$ %{x:,.2f}<extra></extra>",
    ))
    altura = max(altura_min, 30 * len(grp) + (58 if mostrar_titulo else 28))
    lay = _layout_escuro("Ranking de Categorias (R$ e %)" if mostrar_titulo else "", altura)
    lay["bargap"] = 0.30
    lay["margin"] = dict(l=12, r=24, t=42 if mostrar_titulo else 8, b=8)
    lay["xaxis"] = dict(visible=False, range=[0, max_v * 1.54], zeroline=False, fixedrange=True)
    lay["yaxis"] = dict(
        showgrid=False,
        showline=False,
        zeroline=False,
        automargin=True,
        tickfont=dict(color="#cbd5e1", size=12),
        fixedrange=True,
    )
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_top_estabelecimentos(
    df: pd.DataFrame,
    top_n: int = 12,
    mostrar_titulo: bool = True,
    altura_min: int = 330,
) -> go.Figure:
    grp = df.groupby("descricao", as_index=False)["valor"].sum().sort_values("valor", ascending=False).head(top_n)
    grp = grp.iloc[::-1].reset_index(drop=True)
    max_v = float(grp["valor"].max()) if not grp.empty else 1.0
    vistos: dict[str, int] = {}
    nomes_unicos: list[str] = []
    for s in grp["descricao"].astype(str):
        base = s if len(s) <= 28 else s[:26] + "…"
        if base in vistos:
            vistos[base] += 1
            nomes_unicos.append(f"{base} ({vistos[base]})")
        else:
            vistos[base] = 1
            nomes_unicos.append(base)
    marker_kw: dict = dict(color="#28c4ff", line=dict(width=0))
    if _tem_bar_cornerradius():
        marker_kw["cornerradius"] = 5
    fig = go.Figure(go.Bar(
        x=grp["valor"],
        y=nomes_unicos,
        orientation="h",
        marker=marker_kw,
        text=[f" R$ {fmt_brl(v)}" for v in grp["valor"]],
        textposition="outside",
        cliponaxis=False,
        textfont=dict(color="#cbd5e1", size=11.5),
        customdata=grp["descricao"],
        hovertemplate="<b>%{customdata}</b><br>R$ %{x:,.2f}<extra></extra>",
    ))
    altura = max(altura_min, 27 * len(grp) + (56 if mostrar_titulo else 24))
    lay = _layout_escuro(f"Top {len(grp)} Estabelecimentos / Despesas" if mostrar_titulo else "", altura)
    lay["bargap"] = 0.30
    lay["margin"] = dict(l=12, r=24, t=42 if mostrar_titulo else 8, b=8)
    lay["xaxis"] = dict(visible=False, range=[0, max_v * 1.40], zeroline=False, fixedrange=True)
    lay["yaxis"] = dict(
        showgrid=False,
        showline=False,
        zeroline=False,
        categoryorder="array",
        categoryarray=nomes_unicos,
        automargin=True,
        tickfont=dict(color="#cbd5e1", size=11.5),
        fixedrange=True,
    )
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_evolucao_mensal(
    df: pd.DataFrame,
    agrupar_por: str = "categoria",
    mostrar_titulo: bool = True,
    altura: int = 320,
    coluna_tempo: str = "data",
    dia_virada: int = 0,
    dia_venc: int = 0,
    modo_fatura: str = "auto",
    cores_extra: dict[str, str] | None = None,
) -> go.Figure:
    tmp = df.copy()
    if coluna_tempo == "fatura":
        tmp["mes"] = [
            chave_fatura_tx(r, dia_virada=dia_virada, dia_venc=dia_venc, modo=modo_fatura)
            for r in tmp.to_dict("records")
        ]
    else:
        tmp["mes"] = tmp["data"].astype(str).str.slice(0, 7)
    col = "categoria" if agrupar_por == "categoria" else "forma_pagamento"
    pal = {**CORES_CATEGORIAS, **(cores_extra or {})} if col == "categoria" else _CORES_FORMAS
    piv = tmp.pivot_table(index="mes", columns=col, values="valor", aggfunc="sum", fill_value=0.0).sort_index()
    meses_lbl = [f"{m[5:7]}/{m[2:4]}" for m in piv.index]
    fig = go.Figure()
    for nome in piv.columns:
        fig.add_trace(go.Bar(
            name=nome,
            x=meses_lbl,
            y=piv[nome].tolist(),
            marker=dict(color=pal.get(nome, "#9fb3c8"), line=dict(width=0)),
            hovertemplate=f"<b>{nome}</b><br>%{{x}}: R$ %{{y:,.2f}}<extra></extra>",
        ))
    totais = piv.sum(axis=1).tolist()
    max_tot = max(totais) if totais else 1.0
    txt_tot = [
        f"R$ {fmt_brl(t / 1000.0, 1)}k" if len(meses_lbl) > 13 and t >= 1000.0 else f"R$ {fmt_brl(t, 0)}"
        for t in totais
    ]
    fig.add_trace(go.Scatter(
        x=meses_lbl,
        y=totais,
        mode="text",
        text=txt_tot,
        textposition="top center",
        textfont=dict(size=9.5 if len(meses_lbl) >= 10 else 10.5, color="#e2e8f0"),
        cliponaxis=False,
        showlegend=False,
        hoverinfo="skip",
    ))
    if coluna_tempo == "fatura":
        titulo = "Evolução por Fatura" if col == "categoria" else "Evolução por Fatura: Forma de Pagamento"
    else:
        titulo = "Evolução Mensal por Categoria" if col == "categoria" else "Evolução Mensal: Cartão vs Pix / Outros"
    lay = _layout_escuro(titulo if mostrar_titulo else "", altura)
    lay["barmode"] = "stack"
    lay["bargap"] = 0.28
    if _tem_layout_barcornerradius():
        lay["barcornerradius"] = 5
    lay["legend"] = dict(
        orientation="h",
        x=0.5,
        xanchor="center",
        y=-0.16,
        font=dict(size=10, color="#94a3b8"),
        bgcolor="rgba(0,0,0,0)",
    )
    lay["margin"] = dict(l=6, r=6, t=44 if mostrar_titulo else 18, b=58)
    lay["xaxis"] = dict(
        showgrid=False,
        showline=True,
        linecolor=_CARD_DIVIDER_COR,
        linewidth=1,
        tickfont=dict(color="#94a3b8", size=11),
        fixedrange=True,
    )
    lay["yaxis"] = dict(visible=False, range=[0, max_tot * 1.24], zeroline=False, fixedrange=True)
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_por_dia(
    df: pd.DataFrame,
    modo: str = "dia_mes",
    mostrar_titulo: bool = True,
    altura: int = 310,
) -> go.Figure:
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
        xaxis_cfg = dict(
            showgrid=False,
            showline=True,
            linecolor=_CARD_DIVIDER_COR,
            linewidth=1,
            tickfont=dict(color="#94a3b8", size=11.5),
            fixedrange=True,
        )
        bargap = 0.36
    else:
        tmp["k"] = dts.dt.day
        max_dia = int(max(25, min(31, int(tmp["k"].dropna().max()) if tmp["k"].notna().any() else 28)))
        grp = tmp.groupby("k", as_index=False)["valor"].sum().set_index("k").reindex(range(1, max_dia + 1), fill_value=0.0)
        xs = list(range(1, max_dia + 1))
        ys = grp["valor"].tolist()
        cor = "#2ee86c"
        titulo = "Gastos por Dia do Mês"
        ticks = [d for d in (5, 10, 15, 20, 25, 30) if d <= max_dia]
        xaxis_cfg = dict(
            showgrid=False,
            showline=True,
            linecolor=_CARD_DIVIDER_COR,
            linewidth=1,
            tickmode="array",
            tickvals=ticks,
            ticktext=[str(d) for d in ticks],
            tickfont=dict(color="#94a3b8", size=11.5),
            fixedrange=True,
        )
        bargap = 0.32
    max_y = max(ys) if ys else 1.0
    marker_kw: dict = dict(color=cor, line=dict(width=0))
    if _tem_bar_cornerradius():
        marker_kw["cornerradius"] = 5
    fig = go.Figure(go.Bar(
        x=xs,
        y=ys,
        marker=marker_kw,
        hovertemplate="<b>Dia %{x}</b><br>R$ %{y:,.2f}<extra></extra>" if modo != "dia_semana" else "<b>%{x}</b><br>R$ %{y:,.2f}<extra></extra>",
    ))
    lay = _layout_escuro(titulo if mostrar_titulo else "", altura)
    lay["bargap"] = bargap
    lay["margin"] = dict(l=6, r=6, t=42 if mostrar_titulo else 12, b=30)
    lay["xaxis"] = xaxis_cfg
    lay["yaxis"] = dict(visible=False, range=[0, max_y * 1.12], zeroline=False, fixedrange=True)
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_treemap(
    df: pd.DataFrame,
    mostrar_titulo: bool = True,
    altura: int = 315,
    cores_extra: dict[str, str] | None = None,
) -> go.Figure:
    pal_c = {**CORES_CATEGORIAS, **(cores_extra or {})}
    grp = df.groupby(["categoria", "descricao"], as_index=False)["valor"].sum()
    total_geral = float(grp["valor"].sum()) or 1.0
    cats_ord = grp.groupby("categoria")["valor"].sum().sort_values(ascending=False).index.tolist()
    labels: list[str] = []
    parents: list[str] = []
    values: list[float] = []
    colors: list[str] = []
    textos: list[str] = []
    text_colors: list[str] = []

    for c in cats_ord:
        sub = grp[grp["categoria"] == c].sort_values("valor", ascending=False)
        soma_cat = float(sub["valor"].sum())
        cor_cat = pal_c.get(c, "#9fb3c8")
        cor_txt = _cor_texto_contraste(cor_cat)
        labels.append(c)
        parents.append("")
        values.append(soma_cat)
        colors.append(cor_cat)
        textos.append(f"<b>{c}</b>")
        text_colors.append(cor_txt)

        # Agrupa itens muito pequenos para manter o mapa limpo e legível
        top_sub = sub.head(5)
        rest_sub = sub.iloc[5:]
        itens_show: list[tuple[str, float]] = [(str(r["descricao"]), float(r["valor"])) for _, r in top_sub.iterrows()]
        if not rest_sub.empty:
            soma_rest = float(rest_sub["valor"].sum())
            if soma_rest > 0.0:
                itens_show.append((f"Outros ({len(rest_sub)})", soma_rest))

        for nm, v in itens_show:
            nm_curto = nm if len(nm) <= 22 else nm[:20] + "…"
            pct_cat = (v / soma_cat * 100.0) if soma_cat > 0.0 else 0.0
            lbl_u = f"{nm_curto} ({c})" if nm_curto in labels else nm_curto
            labels.append(lbl_u)
            parents.append(c)
            values.append(v)
            colors.append(cor_cat)
            val_fmt = fmt_brl(v, 0) if v >= 100.0 else fmt_brl(v, 2)
            textos.append(f"<b>{nm_curto}</b><br>{val_fmt}<br>{pct_cat:.0f}%")
            text_colors.append(cor_txt)

    marker_kw: dict = dict(
        colors=colors,
        line=dict(color="#0a172c", width=3),
        pad=dict(t=22, l=5, r=5, b=5),
    )
    if _tem_treemap_cornerradius():
        marker_kw["cornerradius"] = 8

    fig = go.Figure(go.Treemap(
        labels=labels,
        parents=parents,
        values=values,
        branchvalues="total",
        marker=marker_kw,
        text=textos,
        texttemplate="%{text}",
        textposition="top left",
        textfont=dict(size=12, color=text_colors),
        pathbar=dict(visible=False),
        hovertemplate="<b>%{label}</b><br>R$ %{value:,.2f}<br>%{percentParent:.1%} da categoria<extra></extra>",
        tiling=dict(packing="squarify", pad=4),
    ))
    lay = _layout_escuro("Mapa de Gastos (Categoria → Estabelecimento)" if mostrar_titulo else "", altura)
    lay["uniformtext"] = dict(minsize=9, mode="hide")
    lay["margin"] = dict(l=2, r=2, t=42 if mostrar_titulo else 4, b=4)
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_formas_pagamento(
    df: pd.DataFrame,
    mostrar_titulo: bool = True,
    mostrar_legenda: bool = True,
    altura: int = 300,
) -> go.Figure:
    grp = df.groupby("forma_pagamento", as_index=False)["valor"].sum().sort_values("valor", ascending=False)
    cores = [_CORES_FORMAS.get(f, "#9fb3c8") for f in grp["forma_pagamento"]]
    total = float(grp["valor"].sum()) or 1.0
    fig = go.Figure(go.Pie(
        labels=grp["forma_pagamento"],
        values=grp["valor"],
        hole=0.58,
        marker=dict(colors=cores, line=dict(color=_CARD_SLICE_BORDA, width=1.4)),
        textinfo="none",
        hovertemplate="<b>%{label}</b><br>R$ %{value:,.2f} (%{percent})<extra></extra>",
        sort=False,
        direction="clockwise",
        rotation=0,
    ))
    lay = _layout_escuro("Cartão vs Pix / Outras Formas" if mostrar_titulo else "", altura)
    lay["showlegend"] = bool(mostrar_legenda)
    if mostrar_legenda:
        lay["legend"] = dict(orientation="h", x=0.5, xanchor="center", y=-0.04, font=dict(size=11, color="#cbd5e1"))
    lay["margin"] = dict(l=12, r=12, t=42 if mostrar_titulo else 8, b=34 if mostrar_legenda else 8)
    lay["annotations"] = [dict(
        text=f"<span style='font-size:13px;color:#cbd5e1;'>Total</span><br><b style='font-size:17px;color:#f8fafc;'>R$ {fmt_brl(total)}</b>",
        x=0.5, y=0.5, align="center", font=dict(size=14, color="#f8fafc"), showarrow=False,
    )]
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig


def criar_fig_orcamento(
    gastos_por_cat: dict[str, float],
    metas_cat: dict[str, float],
    mostrar_titulo: bool = True,
    cats_extra=None,
) -> go.Figure:
    cats = [c for c in todas_categorias(cats_extra) if float(metas_cat.get(c) or 0.0) > 0.0]
    cats.reverse()
    reais = [float(gastos_por_cat.get(c) or 0.0) for c in cats]
    metas = [float(metas_cat.get(c) or 0.0) for c in cats]
    cores_real = ["#f87171" if r > m else "#2ee86c" for r, m in zip(reais, metas)]
    mk_meta: dict = dict(color="rgba(148,163,184,0.34)", line=dict(width=0))
    mk_real: dict = dict(color=cores_real, line=dict(width=0))
    if _tem_bar_cornerradius():
        mk_meta["cornerradius"] = 5
        mk_real["cornerradius"] = 5
    fig = go.Figure()
    fig.add_trace(go.Bar(
        name="Meta Mensal",
        y=cats,
        x=metas,
        orientation="h",
        marker=mk_meta,
        hovertemplate="<b>%{y}</b><br>Meta: R$ %{x:,.2f}<extra></extra>",
    ))
    fig.add_trace(go.Bar(
        name="Gasto Real",
        y=cats,
        x=reais,
        orientation="h",
        marker=mk_real,
        hovertemplate="<b>%{y}</b><br>Real: R$ %{x:,.2f}<extra></extra>",
    ))
    lay = _layout_escuro("Orçamento Mensal: Gasto Real vs Meta" if mostrar_titulo else "", max(300, 42 * len(cats) + 76))
    lay["barmode"] = "group"
    lay["margin"] = dict(l=12, r=24, t=42 if mostrar_titulo else 10, b=40)
    lay["xaxis"] = dict(showgrid=False, showline=True, linecolor=_CARD_DIVIDER_COR, tickprefix="R$ ", tickfont=dict(color="#94a3b8"))
    lay["yaxis"] = dict(showgrid=False, automargin=True, tickfont=dict(color="#cbd5e1", size=12))
    lay["legend"] = dict(orientation="h", x=0.5, xanchor="center", y=-0.16, font=dict(size=11, color="#cbd5e1"))
    fig.update_layout(**lay)
    fig.update_layout(separators=",.")
    return fig