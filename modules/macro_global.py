"""Motor de dados macroeconomicos e fiscais globais (~195 paises) com carga sob demanda."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import ast
import csv
import io
import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata

from bs4 import BeautifulSoup
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import requests

from modules.data_fetcher import HEADERS, _get_http_session

ANO_ALVO_MACRO = datetime.now(timezone.utc).year
TTL_MACRO_MEM = 6 * 3600
TTL_MACRO_DISK = 12 * 3600
_ARQ_CACHE_MACRO = os.path.join(tempfile.gettempdir(), "painel_b3_macro_global_v3.json")
_CACHE_LOCK = threading.Lock()
_CACHE_MEM: dict[str, object] = {"ts": 0.0, "dados": None}


def _norm_m(s: str) -> str:
    if not s:
        return ""
    s2 = unicodedata.normalize("NFKD", str(s))
    s2 = "".join(c for c in s2 if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s2.lower()).strip()


# Grupos geopoliticos / economicos (ISO3)
G20_ISO3 = {
    "ARG", "AUS", "BRA", "CAN", "CHN", "DEU", "FRA", "GBR", "IDN", "IND",
    "ITA", "JPN", "KOR", "MEX", "RUS", "SAU", "TUR", "USA", "ZAF",
}
BRICS_ISO3 = {"BRA", "RUS", "IND", "CHN", "ZAF", "EGY", "ETH", "IRN", "ARE", "IDN"}
EUROZONA_ISO3 = {
    "AUT", "BEL", "HRV", "CYP", "EST", "FIN", "FRA", "DEU", "GRC", "IRL",
    "ITA", "LVA", "LTU", "LUX", "MLT", "NLD", "PRT", "SVK", "SVN", "ESP",
    "BGR",
}
LATAM_ISO3 = {
    "ARG", "BOL", "BRA", "CHL", "COL", "CRI", "CUB", "DOM", "ECU", "SLV",
    "GTM", "HTI", "HND", "MEX", "NIC", "PAN", "PRY", "PER", "URY", "VEN",
}
SUDAMERICA_ISO3 = {
    "ARG", "BOL", "BRA", "CHL", "COL", "ECU", "GUY", "PRY", "PER", "SUR", "URY", "VEN",
}
AM_NORTE_ISO3 = {"CAN", "MEX", "USA"}
AM_CENTRAL_CARIBE_ISO3 = {
    "ATG", "BHS", "BRB", "BLZ", "CRI", "CUB", "DMA", "DOM", "SLV", "GRD",
    "GTM", "HTI", "HND", "JAM", "NIC", "PAN", "KNA", "LCA", "VCT", "TTO",
}
GRUPOS_CONTINENTES_MACRO = [
    "Todos",
    "G20",
    "BRICS",
    "Zona do Euro",
    "Emergentes",
    "Desenvolvidos",
    "América do Sul",
    "América do Norte",
    "América Central/Caribe",
    "América Latina",
    "Europa",
    "Ásia",
    "Oriente Médio",
    "África",
    "Oceania",
]
EMERGENTES_ISO3 = {
    "ARG", "BRA", "CHL", "CHN", "COL", "CZE", "EGY", "GRC", "HUN", "IND",
    "IDN", "KOR", "KWT", "MYS", "MEX", "PER", "PHL", "POL", "QAT", "RUS",
    "SAU", "ZAF", "TWN", "THA", "TUR", "ARE", "VNM", "MAR", "NGA", "KEN",
    "PAK", "ROU", "UKR", "URY", "PRY", "ECU", "SLV", "BOL", "DOM", "CRI",
}
DESENVOLVIDOS_ISO3 = (
    EUROZONA_ISO3
    | {
        "USA", "CAN", "GBR", "CHE", "NOR", "SWE", "DNK", "ISL", "JPN",
        "AUS", "NZL", "SGP", "ISR", "HKG", "TWN", "KOR", "CZE", "AND",
        "LIE", "MCO", "SMR",
    }
)

# Paises com cambio atrelado ou dolarizados (YTD vs USD ~ 0.0% quando nao ha flutuacao livre)
USD_DOLLARIZED_ISO3 = {"USA", "ECU", "SLV", "PAN", "TLS", "FSM", "MHL", "PLW", "ZWE"}
USD_PEGGED_CCY = {"AED", "BHD", "BBD", "BMD", "BSD", "BZD", "DJF", "ERN", "HKD", "JOD", "OMR", "PAB", "QAR", "SAR", "XCD"}
EUR_PEGGED_CCY = {"XOF", "XAF", "BAM", "BGN", "CVE", "DKK", "KMF", "STN"}

# Catalogo soberano base: iso3 -> (iso2, nome_pt, nome_en, moeda, regiao, regime_cambial_monetario)
PAISES_BASE: dict[str, tuple[str, str, str, str, str, str]] = {
    "AFG": ("AF", "Afeganistão", "Afghanistan", "AFN", "Ásia", "Flutuante Administrado / Meta Base Monetária"),
    "ZAF": ("ZA", "África do Sul", "South Africa", "ZAR", "África", "Flutuante / Metas de Inflação"),
    "ALB": ("AL", "Albânia", "Albania", "ALL", "Europa", "Flutuante / Metas de Inflação"),
    "DEU": ("DE", "Alemanha", "Germany", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "AND": ("AD", "Andorra", "Andorra", "EUR", "Europa", "Euroizado (EUR) / Sem BC próprio"),
    "AGO": ("AO", "Angola", "Angola", "AOA", "África", "Flutuante Administrado / Meta Monetária"),
    "ATG": ("AG", "Antígua e Barbuda", "Antigua and Barbuda", "XCD", "América Central/Caribe", "Currency Board (USD) / ECCB"),
    "SAU": ("SA", "Arábia Saudita", "Saudi Arabia", "SAR", "Oriente Médio", "Peg ao USD / Âncora Cambial"),
    "DZA": ("DZ", "Argélia", "Algeria", "DZD", "África", "Flutuante Administrado / Controle Cambial"),
    "ARG": ("AR", "Argentina", "Argentina", "ARS", "América Latina", "Bandas / Crawling Peg Administrado"),
    "ARM": ("AM", "Armênia", "Armenia", "AMD", "Ásia", "Flutuante / Metas de Inflação"),
    "AUS": ("AU", "Austrália", "Australia", "AUD", "Oceania", "Flutuante / Metas de Inflação"),
    "AUT": ("AT", "Áustria", "Austria", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "AZE": ("AZ", "Azerbaijão", "Azerbaijan", "AZN", "Ásia", "Peg Estabilizado ao USD"),
    "BHS": ("BS", "Bahamas", "Bahamas", "BSD", "América Central/Caribe", "Peg ao USD / Âncora Cambial"),
    "BGD": ("BD", "Bangladesh", "Bangladesh", "BDT", "Ásia", "Crawling Peg / Agregados Monetários"),
    "BRB": ("BB", "Barbados", "Barbados", "BBD", "América Central/Caribe", "Peg ao USD / Âncora Cambial"),
    "BHR": ("BH", "Bahrein", "Bahrain", "BHD", "Oriente Médio", "Peg ao USD / Âncora Cambial"),
    "BEL": ("BE", "Bélgica", "Belgium", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "BLZ": ("BZ", "Belize", "Belize", "BZD", "América Central/Caribe", "Peg ao USD / Âncora Cambial"),
    "BEN": ("BJ", "Benim", "Benin", "XOF", "África", "Peg ao EUR / UEMOA (BCEAO)"),
    "BLR": ("BY", "Belarus", "Belarus", "BYN", "Europa", "Cesta Administrada / Controle Monetário"),
    "BOL": ("BO", "Bolívia", "Bolivia", "BOB", "América Latina", "Peg Estabilizado ao USD"),
    "BIH": ("BA", "Bósnia e Herzegovina", "Bosnia and Herzegovina", "BAM", "Europa", "Currency Board (EUR)"),
    "BWA": ("BW", "Botsuana", "Botswana", "BWP", "África", "Crawling Peg (Cesta ZAR/SDR)"),
    "BRA": ("BR", "Brasil", "Brazil", "BRL", "América Latina", "Flutuante / Metas de Inflação"),
    "BRN": ("BN", "Brunei", "Brunei", "BND", "Ásia", "Currency Board (SGD)"),
    "BGR": ("BG", "Bulgária", "Bulgaria", "EUR", "Europa", "Flutuante (EUR) / BCE (Adoção EUR 2026)"),
    "BFA": ("BF", "Burkina Faso", "Burkina Faso", "XOF", "África", "Peg ao EUR / UEMOA (BCEAO)"),
    "BDI": ("BI", "Burundi", "Burundi", "BIF", "África", "Flutuante Administrado / Meta Monetária"),
    "BTN": ("BT", "Butão", "Bhutan", "BTN", "Ásia", "Peg à Rupia Indiana (INR)"),
    "CPV": ("CV", "Cabo Verde", "Cape Verde", "CVE", "África", "Peg ao EUR / Âncora Cambial"),
    "CMR": ("CM", "Camarões", "Cameroon", "XAF", "África", "Peg ao EUR / CEMAC (BEAC)"),
    "KHM": ("KH", "Camboja", "Cambodia", "KHR", "Ásia", "Flutuante Administrado / Alta Dolarização"),
    "CAN": ("CA", "Canadá", "Canada", "CAD", "América do Norte", "Flutuante / Metas de Inflação"),
    "QAT": ("QA", "Catar", "Qatar", "QAR", "Oriente Médio", "Peg ao USD / Âncora Cambial"),
    "KAZ": ("KZ", "Cazaquistão", "Kazakhstan", "KZT", "Ásia", "Flutuante / Metas de Inflação"),
    "TCD": ("TD", "Chade", "Chad", "XAF", "África", "Peg ao EUR / CEMAC (BEAC)"),
    "CHL": ("CL", "Chile", "Chile", "CLP", "América Latina", "Flutuante / Metas de Inflação"),
    "CHN": ("CN", "China", "China", "CNY", "Ásia", "Flutuante Administrado (Cesta) / PBOC"),
    "CYP": ("CY", "Chipre", "Cyprus", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "SGP": ("SG", "Singapura", "Singapore", "SGD", "Ásia", "Banda Cambial (S$NEER) / MAS"),
    "COL": ("CO", "Colômbia", "Colombia", "COP", "América Latina", "Flutuante / Metas de Inflação"),
    "COM": ("KM", "Comores", "Comoros", "KMF", "África", "Peg ao EUR / Âncora Cambial"),
    "COG": ("CG", "Congo", "Republic of the Congo", "XAF", "África", "Peg ao EUR / CEMAC (BEAC)"),
    "COD": ("CD", "Congo (RD)", "DR Congo", "CDF", "África", "Flutuante Administrado / Meta Monetária"),
    "KOR": ("KR", "Coreia do Sul", "South Korea", "KRW", "Ásia", "Flutuante / Metas de Inflação"),
    "CIV": ("CI", "Costa do Marfim", "Ivory Coast", "XOF", "África", "Peg ao EUR / UEMOA (BCEAO)"),
    "CRI": ("CR", "Costa Rica", "Costa Rica", "CRC", "América Latina", "Flutuante Administrado / Metas de Inflação"),
    "HRV": ("HR", "Croácia", "Croatia", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "CUB": ("CU", "Cuba", "Cuba", "CUP", "América Central/Caribe", "Peg Administrado / Controle Cambial"),
    "DNK": ("DK", "Dinamarca", "Denmark", "DKK", "Europa", "Peg ao EUR (ERM II ±2,25%)"),
    "DJI": ("DJ", "Djibuti", "Djibouti", "DJF", "África", "Currency Board (USD)"),
    "DMA": ("DM", "Dominica", "Dominica", "XCD", "América Central/Caribe", "Currency Board (USD) / ECCB"),
    "EGY": ("EG", "Egito", "Egypt", "EGP", "África", "Flutuante / Transição Metas de Inflação"),
    "SLV": ("SV", "El Salvador", "El Salvador", "USD", "América Latina", "Dolarizado (USD) / Sem BC Emissor"),
    "ARE": ("AE", "Emirados Árabes", "United Arab Emirates", "AED", "Oriente Médio", "Peg ao USD / Âncora Cambial"),
    "ECU": ("EC", "Equador", "Ecuador", "USD", "América Latina", "Dolarizado (USD) / Sem BC Emissor"),
    "ERI": ("ER", "Eritreia", "Eritrea", "ERN", "África", "Peg ao USD / Controle Cambial"),
    "SVK": ("SK", "Eslováquia", "Slovakia", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "SVN": ("SI", "Eslovênia", "Slovenia", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "ESP": ("ES", "Espanha", "Spain", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "USA": ("US", "Estados Unidos", "United States", "USD", "América do Norte", "Flutuante / Mandato Dual Fed (2% PCE)"),
    "EST": ("EE", "Estônia", "Estonia", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "SWZ": ("SZ", "Essuatíni", "Eswatini", "SZL", "África", "Peg ao Rand Sul-Africano (ZAR)"),
    "ETH": ("ET", "Etiópia", "Ethiopia", "ETB", "África", "Flutuante Administrado / Reforma Cambial"),
    "FJI": ("FJ", "Fiji", "Fiji", "FJD", "Oceania", "Peg a Cesta de Moedas"),
    "PHL": ("PH", "Filipinas", "Philippines", "PHP", "Ásia", "Flutuante / Metas de Inflação"),
    "FIN": ("FI", "Finlândia", "Finland", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "FRA": ("FR", "França", "France", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "GAB": ("GA", "Gabão", "Gabon", "XAF", "África", "Peg ao EUR / CEMAC (BEAC)"),
    "GMB": ("GM", "Gâmbia", "Gambia", "GMD", "África", "Flutuante / Meta Base Monetária"),
    "GHA": ("GH", "Gana", "Ghana", "GHS", "África", "Flutuante / Metas de Inflação"),
    "GEO": ("GE", "Geórgia", "Georgia", "GEL", "Ásia", "Flutuante / Metas de Inflação"),
    "GRD": ("GD", "Granada", "Grenada", "XCD", "América Central/Caribe", "Currency Board (USD) / ECCB"),
    "GRC": ("GR", "Grécia", "Greece", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "GTM": ("GT", "Guatemala", "Guatemala", "GTQ", "América Latina", "Flutuante Administrado / Metas de Inflação"),
    "GUY": ("GY", "Guiana", "Guyana", "GYD", "América do Sul", "Peg Estabilizado ao USD"),
    "GIN": ("GN", "Guiné", "Guinea", "GNF", "África", "Flutuante Administrado / Meta Monetária"),
    "GNB": ("GW", "Guiné-Bissau", "Guinea-Bissau", "XOF", "África", "Peg ao EUR / UEMOA (BCEAO)"),
    "GNQ": ("GQ", "Guiné Equatorial", "Equatorial Guinea", "XAF", "África", "Peg ao EUR / CEMAC (BEAC)"),
    "HTI": ("HT", "Haiti", "Haiti", "HTG", "América Latina", "Flutuante Administrado / Meta Monetária"),
    "HND": ("HN", "Honduras", "Honduras", "HNL", "América Latina", "Crawling Band ao USD"),
    "HKG": ("HK", "Hong Kong", "Hong Kong", "HKD", "Ásia", "Currency Board (USD) / HKMA"),
    "HUN": ("HU", "Hungria", "Hungary", "HUF", "Europa", "Flutuante / Metas de Inflação"),
    "YEM": ("YE", "Iêmen", "Yemen", "YER", "Oriente Médio", "Flutuante Administrado / Fragmentado"),
    "IND": ("IN", "Índia", "India", "INR", "Ásia", "Flutuante / Metas de Inflação (RBI)"),
    "IDN": ("ID", "Indonésia", "Indonesia", "IDR", "Ásia", "Flutuante / Metas de Inflação (BI)"),
    "IRN": ("IR", "Irã", "Iran", "IRR", "Oriente Médio", "Taxa Administrada / Controle Cambial"),
    "IRQ": ("IQ", "Iraque", "Iraq", "IQD", "Oriente Médio", "Peg ao USD / Âncora Cambial"),
    "IRL": ("IE", "Irlanda", "Ireland", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "ISL": ("IS", "Islândia", "Iceland", "ISK", "Europa", "Flutuante / Metas de Inflação"),
    "ISR": ("IL", "Israel", "Israel", "ILS", "Oriente Médio", "Flutuante / Metas de Inflação"),
    "ITA": ("IT", "Itália", "Italy", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "JAM": ("JM", "Jamaica", "Jamaica", "JMD", "América Central/Caribe", "Flutuante / Metas de Inflação"),
    "JPN": ("JP", "Japão", "Japan", "JPY", "Ásia", "Flutuante / Meta de Inflação BoJ (2%)"),
    "JOR": ("JO", "Jordânia", "Jordan", "JOD", "Oriente Médio", "Peg ao USD / Âncora Cambial"),
    "KIR": ("KI", "Kiribati", "Kiribati", "AUD", "Oceania", "Uso do AUD / Sem BC Emissor"),
    "KWT": ("KW", "Kuwait", "Kuwait", "KWD", "Oriente Médio", "Peg a Cesta de Moedas (Peso USD)"),
    "LAO": ("LA", "Laos", "Laos", "LAK", "Ásia", "Flutuante Administrado / Meta Monetária"),
    "LSO": ("LS", "Lesoto", "Lesotho", "LSL", "África", "Peg ao Rand Sul-Africano (ZAR)"),
    "LVA": ("LV", "Letônia", "Latvia", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "LBN": ("LB", "Líbano", "Lebanon", "LBP", "Oriente Médio", "Peg Administrado / Reestruturação"),
    "LBR": ("LR", "Libéria", "Liberia", "LRD", "África", "Flutuante Administrado / Bimonetário"),
    "LBY": ("LY", "Líbia", "Libya", "LYD", "África", "Peg ao SDR / Controle Cambial"),
    "LIE": ("LI", "Liechtenstein", "Liechtenstein", "CHF", "Europa", "União Monetária (CHF) / SNB"),
    "LTU": ("LT", "Lituânia", "Lithuania", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "LUX": ("LU", "Luxemburgo", "Luxembourg", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "MKD": ("MK", "Macedônia do Norte", "North Macedonia", "MKD", "Europa", "Peg Estabilizado ao EUR"),
    "MDG": ("MG", "Madagascar", "Madagascar", "MGA", "África", "Flutuante / Transição Metas de Inflação"),
    "MYS": ("MY", "Malásia", "Malaysia", "MYR", "Ásia", "Flutuante / Estabilidade de Preços (BNM)"),
    "MWI": ("MW", "Malaui", "Malawi", "MWK", "África", "Flutuante Administrado / Meta Monetária"),
    "MDV": ("MV", "Maldivas", "Maldives", "MVR", "Ásia", "Peg Estabilizado ao USD"),
    "MLI": ("ML", "Mali", "Mali", "XOF", "África", "Peg ao EUR / UEMOA (BCEAO)"),
    "MLT": ("MT", "Malta", "Malta", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "MAR": ("MA", "Marrocos", "Morocco", "MAD", "África", "Banda Cambial (EUR/USD) / Transição MI"),
    "MHL": ("MH", "Ilhas Marshall", "Marshall Islands", "USD", "Oceania", "Dolarizado (USD) / Sem BC Emissor"),
    "MUS": ("MU", "Maurício", "Mauritius", "MUR", "África", "Flutuante Administrado / Meta de Inflação"),
    "MRT": ("MR", "Mauritânia", "Mauritania", "MRU", "África", "Flutuante Administrado / Meta Monetária"),
    "MEX": ("MX", "México", "Mexico", "MXN", "América Latina", "Flutuante / Metas de Inflação (Banxico)"),
    "MMR": ("MM", "Mianmar", "Myanmar", "MMK", "Ásia", "Flutuante Administrado / Controle Cambial"),
    "FSM": ("FM", "Micronésia", "Micronesia", "USD", "Oceania", "Dolarizado (USD) / Sem BC Emissor"),
    "MOZ": ("MZ", "Moçambique", "Mozambique", "MZN", "África", "Flutuante Administrado / Metas de Inflação"),
    "MDA": ("MD", "Moldávia", "Moldova", "MDL", "Europa", "Flutuante / Metas de Inflação"),
    "MCO": ("MC", "Mônaco", "Monaco", "EUR", "Europa", "Euroizado (EUR) / Sem BC Emissor"),
    "MNG": ("MN", "Mongólia", "Mongolia", "MNT", "Ásia", "Flutuante Administrado / Metas de Inflação"),
    "MNE": ("ME", "Montenegro", "Montenegro", "EUR", "Europa", "Euroizado (EUR) / Sem BC Emissor"),
    "NAM": ("NA", "Namíbia", "Namibia", "NAD", "África", "Peg ao Rand Sul-Africano (ZAR)"),
    "NRU": ("NR", "Nauru", "Nauru", "AUD", "Oceania", "Uso do AUD / Sem BC Emissor"),
    "NPL": ("NP", "Nepal", "Nepal", "NPR", "Ásia", "Peg à Rupia Indiana (INR)"),
    "NIC": ("NI", "Nicarágua", "Nicaragua", "NIO", "América Latina", "Crawling Peg ao USD"),
    "NER": ("NE", "Níger", "Niger", "XOF", "África", "Peg ao EUR / UEMOA (BCEAO)"),
    "NGA": ("NG", "Nigéria", "Nigeria", "NGN", "África", "Flutuante Administrado / Transição MI"),
    "NOR": ("NO", "Noruega", "Norway", "NOK", "Europa", "Flutuante / Metas de Inflação"),
    "NZL": ("NZ", "Nova Zelândia", "New Zealand", "NZD", "Oceania", "Flutuante / Metas de Inflação (RBNZ)"),
    "OMN": ("OM", "Omã", "Oman", "OMR", "Oriente Médio", "Peg ao USD / Âncora Cambial"),
    "NLD": ("NL", "Países Baixos", "Netherlands", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "PLW": ("PW", "Palau", "Palau", "USD", "Oceania", "Dolarizado (USD) / Sem BC Emissor"),
    "PAN": ("PA", "Panamá", "Panama", "USD", "América Latina", "Dolarizado (USD/PAB) / Sem BC Emissor"),
    "PNG": ("PG", "Papua-Nova Guiné", "Papua New Guinea", "PGK", "Oceania", "Crawling Arrangement / Meta Monetária"),
    "PAK": ("PK", "Paquistão", "Pakistan", "PKR", "Ásia", "Flutuante / Transição Metas de Inflação"),
    "PRY": ("PY", "Paraguai", "Paraguay", "PYG", "América Latina", "Flutuante / Metas de Inflação"),
    "PER": ("PE", "Peru", "Peru", "PEN", "América Latina", "Flutuante Administrado / Metas de Inflação"),
    "POL": ("PL", "Polônia", "Poland", "PLN", "Europa", "Flutuante / Metas de Inflação"),
    "PRT": ("PT", "Portugal", "Portugal", "EUR", "Europa", "Flutuante (EUR) / BCE Metas de Estabilidade"),
    "KEN": ("KE", "Quênia", "Kenya", "KES", "África", "Flutuante / Metas de Inflação"),
    "KGZ": ("KG", "Quirguistão", "Kyrgyzstan", "KGS", "Ásia", "Flutuante Administrado / Meta Monetária"),
    "GBR": ("GB", "Reino Unido", "United Kingdom", "GBP", "Europa", "Flutuante / Metas de Inflação (BoE)"),
    "CAF": ("CF", "Rep. Centro-Africana", "Central African Republic", "XAF", "África", "Peg ao EUR / CEMAC (BEAC)"),
    "DOM": ("DO", "Rep. Dominicana", "Dominican Republic", "DOP", "América Latina", "Flutuante Administrado / Metas de Inflação"),
    "CZE": ("CZ", "República Tcheca", "Czech Republic", "CZK", "Europa", "Flutuante / Metas de Inflação"),
    "ROU": ("RO", "Romênia", "Romania", "RON", "Europa", "Flutuante Administrado / Metas de Inflação"),
    "RWA": ("RW", "Ruanda", "Rwanda", "RWF", "África", "Flutuante Administrado / Meta de Inflação"),
    "RUS": ("RU", "Rússia", "Russia", "RUB", "Europa/Ásia", "Flutuante / Metas de Inflação (CBR)"),
    "WSM": ("WS", "Samoa", "Samoa", "WST", "Oceania", "Peg a Cesta de Moedas"),
    "SMR": ("SM", "San Marino", "San Marino", "EUR", "Europa", "Euroizado (EUR) / Sem BC Emissor"),
    "LCA": ("LC", "Santa Lúcia", "Saint Lucia", "XCD", "América Central/Caribe", "Currency Board (USD) / ECCB"),
    "KNA": ("KN", "São Cristóvão e Névis", "Saint Kitts and Nevis", "XCD", "América Central/Caribe", "Currency Board (USD) / ECCB"),
    "STP": ("ST", "São Tomé e Príncipe", "Sao Tome and Principe", "STN", "África", "Peg ao EUR / Âncora Cambial"),
    "VCT": ("VC", "São Vicente e Granadinas", "Saint Vincent and the Grenadines", "XCD", "América Central/Caribe", "Currency Board (USD) / ECCB"),
    "SEN": ("SN", "Senegal", "Senegal", "XOF", "África", "Peg ao EUR / UEMOA (BCEAO)"),
    "SLE": ("SL", "Serra Leoa", "Sierra Leone", "SLE", "África", "Flutuante / Meta Monetária"),
    "SRB": ("RS", "Sérvia", "Serbia", "RSD", "Europa", "Flutuante Administrado / Metas de Inflação"),
    "SYC": ("SC", "Seicheles", "Seychelles", "SCR", "África", "Flutuante / Meta de Inflação"),
    "SYR": ("SY", "Síria", "Syria", "SYP", "Oriente Médio", "Flutuante Administrado / Controle Cambial"),
    "SOM": ("SO", "Somália", "Somalia", "SOS", "África", "Flutuante / Dolarização Informal"),
    "LKA": ("LK", "Sri Lanka", "Sri Lanka", "LKR", "Ásia", "Flutuante / Metas de Inflação"),
    "SDN": ("SD", "Sudão", "Sudan", "SDG", "África", "Flutuante Administrado / Controle Cambial"),
    "SSD": ("SS", "Sudão do Sul", "South Sudan", "SSP", "África", "Flutuante Administrado / Meta Monetária"),
    "SWE": ("SE", "Suécia", "Sweden", "SEK", "Europa", "Flutuante / Metas de Inflação (Riksbank)"),
    "CHE": ("CH", "Suíça", "Switzerland", "CHF", "Europa", "Flutuante / Estabilidade de Preços (SNB)"),
    "SUR": ("SR", "Suriname", "Suriname", "SRD", "América do Sul", "Flutuante / Meta Base Monetária"),
    "THA": ("TH", "Tailândia", "Thailand", "THB", "Ásia", "Flutuante / Metas de Inflação (BoT)"),
    "TWN": ("TW", "Taiwan", "Taiwan", "TWD", "Ásia", "Flutuante Administrado / Estabilidade (CBC)"),
    "TJK": ("TJ", "Tajiquistão", "Tajikistan", "TJS", "Ásia", "Flutuante Administrado / Transição MI"),
    "TZA": ("TZ", "Tanzânia", "Tanzania", "TZS", "África", "Flutuante Administrado / Meta Monetária"),
    "TLS": ("TL", "Timor-Leste", "Timor-Leste", "USD", "Ásia", "Dolarizado (USD) / Sem BC Emissor"),
    "TGO": ("TG", "Togo", "Togo", "XOF", "África", "Peg ao EUR / UEMOA (BCEAO)"),
    "TON": ("TO", "Tonga", "Tonga", "TOP", "Oceania", "Peg a Cesta de Moedas"),
    "TTO": ("TT", "Trinidad e Tobago", "Trinidad and Tobago", "TTD", "América Central/Caribe", "Peg Estabilizado ao USD"),
    "TUN": ("TN", "Tunísia", "Tunisia", "TND", "África", "Flutuante Administrado / Meta Monetária"),
    "TKM": ("TM", "Turcomenistão", "Turkmenistan", "TMT", "Ásia", "Peg ao USD / Controle Cambial"),
    "TUR": ("TR", "Turquia", "Turkey", "TRY", "Europa/Ásia", "Flutuante / Metas de Inflação (CBRT)"),
    "TUV": ("TV", "Tuvalu", "Tuvalu", "AUD", "Oceania", "Uso do AUD / Sem BC Emissor"),
    "UKR": ("UA", "Ucrânia", "Ukraine", "UAH", "Europa", "Flexibilidade Administrada / Metas de Inflação"),
    "UGA": ("UG", "Uganda", "Uganda", "UGX", "África", "Flutuante / Metas de Inflação"),
    "URY": ("UY", "Uruguai", "Uruguay", "UYU", "América Latina", "Flutuante / Metas de Inflação"),
    "UZB": ("UZ", "Uzbequistão", "Uzbekistan", "UZS", "Ásia", "Flutuante / Metas de Inflação"),
    "VUT": ("VU", "Vanuatu", "Vanuatu", "VUV", "Oceania", "Peg a Cesta de Moedas"),
    "VEN": ("VE", "Venezuela", "Venezuela", "VES", "América Latina", "Flutuante Administrado / Alta Dolarização"),
    "VNM": ("VN", "Vietnã", "Vietnam", "VND", "Ásia", "Crawling Arrangement vs USD"),
    "ZMB": ("ZM", "Zâmbia", "Zambia", "ZMW", "África", "Flutuante / Metas de Inflação"),
    "ZWE": ("ZW", "Zimbábue", "Zimbabwe", "ZWG", "África", "Flutuante Administrado (ZiG) / Bimonetário"),
}

# Aliases em ingles/variantes -> ISO3 para casar Wikipedia / WorldGovernmentBonds / BIS
ALIASES_PAIS_ISO3: dict[str, str] = {
    "united states": "USA", "us": "USA", "usa": "USA", "u s": "USA", "united states of america": "USA",
    "united kingdom": "GBR", "uk": "GBR", "great britain": "GBR", "britain": "GBR",
    "south korea": "KOR", "korea republic of": "KOR", "republic of korea": "KOR", "korea rep": "KOR", "korea": "KOR",
    "russia": "RUS", "russian federation": "RUS",
    "turkiye": "TUR", "turkey": "TUR",
    "czechia": "CZE", "czech republic": "CZE",
    "slovak republic": "SVK", "slovakia": "SVK",
    "egypt arab rep": "EGY", "egypt": "EGY",
    "iran islamic rep": "IRN", "iran": "IRN",
    "venezuela rb": "VEN", "venezuela": "VEN",
    "viet nam": "VNM", "vietnam": "VNM",
    "hong kong sar china": "HKG", "hong kong sar": "HKG", "hong kong": "HKG",
    "taiwan province of china": "TWN", "taiwan": "TWN",
    "cote d ivoire": "CIV", "ivory coast": "CIV",
    "congo dem rep": "COD", "democratic republic of the congo": "COD", "dr congo": "COD", "congo democratic republic": "COD",
    "congo rep": "COG", "republic of the congo": "COG", "congo": "COG",
    "kyrgyz republic": "KGZ", "kyrgyzstan": "KGZ",
    "lao pdr": "LAO", "laos": "LAO",
    "gambia the": "GMB", "the gambia": "GMB", "gambia": "GMB",
    "bahamas the": "BHS", "the bahamas": "BHS", "bahamas": "BHS",
    "yemen rep": "YEM", "yemen": "YEM",
    "syrian arab republic": "SYR", "syria": "SYR",
    "eswatini": "SWZ", "swaziland": "SWZ",
    "cabo verde": "CPV", "cape verde": "CPV",
    "north macedonia": "MKD", "macedonia": "MKD",
    "brunei darussalam": "BRN", "brunei": "BRN",
    "myanmar": "MMR", "burma": "MMR",
    "tanzania": "TZA", "united republic of tanzania": "TZA",
    "moldova": "MDA", "republic of moldova": "MDA",
    "dominican republic": "DOM", "bolivia": "BOL", "brazil": "BRA", "brasil": "BRA",
    "argentina": "ARG", "china": "CHN", "japan": "JPN", "germany": "DEU", "france": "FRA",
    "italy": "ITA", "spain": "ESP", "portugal": "PRT", "netherlands": "NLD", "holland": "NLD",
    "switzerland": "CHE", "sweden": "SWE", "norway": "NOR", "denmark": "DNK", "finland": "FIN",
    "poland": "POL", "hungary": "HUN", "romania": "ROU", "greece": "GRC", "ireland": "IRL",
    "austria": "AUT", "belgium": "BEL", "australia": "AUS", "new zealand": "NZL",
    "canada": "CAN", "mexico": "MEX", "chile": "CHL", "colombia": "COL", "peru": "PER",
    "uruguay": "URY", "paraguay": "PRY", "ecuador": "ECU", "el salvador": "SLV",
    "haiti": "HTI", "india": "IND", "indonesia": "IDN", "thailand": "THA", "malaysia": "MYS",
    "philippines": "PHL", "singapore": "SGP", "israel": "ISR", "saudi arabia": "SAU",
    "united arab emirates": "ARE", "uae": "ARE", "qatar": "QAT", "kuwait": "KWT",
    "oman": "OMN", "bahrain": "BHR", "jordan": "JOR", "lebanon": "LBN", "iraq": "IRQ",
    "south africa": "ZAF", "nigeria": "NGA", "kenya": "KEN", "morocco": "MAR",
    "ghana": "GHA", "angola": "AGO", "pakistan": "PAK", "bangladesh": "BGD",
    "sri lanka": "LKA", "ukraine": "UKR", "belarus": "BLR", "kazakhstan": "KAZ",
    "uzbekistan": "UZB", "serbia": "SRB", "croatia": "HRV", "bulgaria": "BGR",
    "slovenia": "SVN", "estonia": "EST", "latvia": "LVA", "lithuania": "LTU",
    "iceland": "ISL", "luxembourg": "LUX", "malta": "MLT", "cyprus": "CYP",
    "bosnia and herzegovina": "BIH", "albania": "ALB", "montenegro": "MNE",
    "georgia": "GEO", "armenia": "ARM", "azerbaijan": "AZE", "mongolia": "MNG",
    "tunisia": "TUN", "algeria": "DZA", "ethiopia": "ETH", "senegal": "SEN",
    "mozambique": "MOZ", "zambia": "ZMB", "botswana": "BWA", "namibia": "NAM",
    "uganda": "UGA", "rwanda": "RWA", "costa rica": "CRI", "panama": "PAN",
    "guatemala": "GTM", "honduras": "HND", "nicaragua": "NIC", "jamaica": "JAM",
    "trinidad and tobago": "TTO",
}
for _i3, _tup in PAISES_BASE.items():
    ALIASES_PAIS_ISO3.setdefault(_norm_m(_tup[1]), _i3)
    ALIASES_PAIS_ISO3.setdefault(_norm_m(_tup[2]), _i3)


def resolver_iso3_pais(nome: str) -> str | None:
    if not nome:
        return None
    s_up = str(nome).strip().upper()
    if len(s_up) == 3 and s_up in PAISES_BASE:
        return s_up
    limpo = re.sub(r"\[.*?\]|\(.*?\)", " ", str(nome))
    n = _norm_m(limpo)
    if n in ALIASES_PAIS_ISO3:
        return ALIASES_PAIS_ISO3[n]
    return None


def _ler_cache_disco_macro() -> dict | None:
    try:
        if not os.path.exists(_ARQ_CACHE_MACRO):
            return None
        with open(_ARQ_CACHE_MACRO, "r", encoding="utf-8") as f:
            obj = json.load(f)
        ts = float(obj.get("ts") or 0.0)
        if (time.time() - ts) <= TTL_MACRO_DISK and isinstance(obj.get("dados"), dict):
            return obj["dados"]
    except Exception:
        pass
    return None


def _salvar_cache_disco_macro(dados: dict):
    try:
        tmp = _ARQ_CACHE_MACRO + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "dados": dados}, f, ensure_ascii=False)
        os.replace(tmp, _ARQ_CACHE_MACRO)
    except Exception:
        pass


def obter_macro_global_cache() -> dict | None:
    with _CACHE_LOCK:
        ts = float(_CACHE_MEM.get("ts") or 0.0)
        if _CACHE_MEM.get("dados") is not None and (time.monotonic() - ts) <= TTL_MACRO_MEM:
            return _CACHE_MEM["dados"]  # type: ignore[return-value]
    disk = _ler_cache_disco_macro()
    if disk is not None:
        with _CACHE_LOCK:
            _CACHE_MEM["ts"] = time.monotonic()
            _CACHE_MEM["dados"] = disk
        return disk
    return None


def limpar_cache_macro_global():
    with _CACHE_LOCK:
        _CACHE_MEM["ts"] = 0.0
        _CACHE_MEM["dados"] = None
    try:
        if os.path.exists(_ARQ_CACHE_MACRO):
            os.remove(_ARQ_CACHE_MACRO)
    except Exception:
        pass


def _parse_num_m(txt) -> float | None:
    if txt is None:
        return None
    if isinstance(txt, (int, float)):
        v = float(txt)
        return None if (math.isnan(v) or math.isinf(v)) else v
    s = str(txt).strip()
    if not s or s in {"-", "—", "–", "N/A", "n/a", "..", "..."}:
        return None
    s = re.sub(r"\[.*?\]", "", s).replace("%", "").replace("bps", "").strip()
    s = s.replace("\u2212", "-").replace(" ", "")
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        v = float(m.group(0))
        return None if (math.isnan(v) or math.isinf(v)) else v
    except Exception:
        return None


_IMF_SEM = threading.Semaphore(3)
_WIKI_HEADERS = {
    "User-Agent": "PainelValuationB3/2.0 (https://github.com/tsiqueirasst/painel-acoes-b3) python-requests",
    "Accept": "application/json",
}
_WEB_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.google.com/",
}


def _wiki_parse_soup(page_title: str) -> BeautifulSoup | None:
    sess = _get_http_session()
    try:
        u = f"https://en.wikipedia.org/w/api.php?action=parse&page={page_title}&prop=text&format=json"
        r = sess.get(u, timeout=18, headers=_WIKI_HEADERS)
        if r.status_code == 200:
            html_txt = (((r.json() or {}).get("parse") or {}).get("text") or {}).get("*")
            if html_txt:
                return BeautifulSoup(html_txt, "lxml")
    except Exception:
        pass
    try:
        r2 = sess.get(f"https://en.wikipedia.org/wiki/{page_title}", timeout=16, headers=_WIKI_HEADERS)
        if r2.status_code == 200:
            return BeautifulSoup(r2.text, "lxml")
    except Exception:
        pass
    return None


_HIST_SERIES_IMF: dict[str, dict[str, dict[int, float]]] = {}
_HIST_IMF_LOCK = threading.Lock()


def _fetch_imf_indicador(codigo: str) -> dict[str, tuple[float, int]]:
    out: dict[str, tuple[float, int]] = {}
    anos_busca = [ANO_ALVO_MACRO] + list(range(ANO_ALVO_MACRO - 1, 1994, -1))
    pers_q = ",".join(str(y) for y in sorted(anos_busca))
    url = f"https://www.imf.org/external/datamapper/api/v1/{codigo}?periods={pers_q}"
    sess = _get_http_session()
    imf_hdrs = {**_WEB_HEADERS, "Accept": "application/json, text/plain, */*"}
    for tent in range(2):
        try:
            with _IMF_SEM:
                r = sess.get(url, timeout=22, headers=imf_hdrs)
            if r.status_code == 200:
                vals = ((r.json() or {}).get("values") or {}).get(codigo) or {}
                hist_cd: dict[str, dict[int, float]] = {}
                for iso3, serie in vals.items():
                    if not isinstance(serie, dict) or len(str(iso3)) != 3:
                        continue
                    iso_up = str(iso3).upper()
                    m_anos: dict[int, float] = {}
                    for k_y, v_y in serie.items():
                        try:
                            ano_k = int(str(k_y)[:4])
                            fv_y = _parse_num_m(v_y)
                            if fv_y is not None:
                                m_anos[ano_k] = fv_y
                        except Exception:
                            pass
                    if m_anos:
                        hist_cd[iso_up] = m_anos
                    for yr in sorted(anos_busca, reverse=True):
                        if yr in m_anos:
                            out[iso_up] = (m_anos[yr], yr)
                            break
                if hist_cd:
                    with _HIST_IMF_LOCK:
                        _HIST_SERIES_IMF[codigo] = hist_cd
                        if codigo == "GGXONLB_NGDP" and "_CACHE_MEM" in globals() and isinstance(_CACHE_MEM.get("dados"), dict):
                            _CACHE_MEM["dados"]["imf_hist_prim"] = hist_cd
                if out:
                    return out
        except Exception:
            pass
        if tent == 0:
            time.sleep(0.5)

    # Fallback via DBnomics IMF/WEO (formato com dois-pontos e hifen: WEO:latest)
    for ds_code in ("WEO:latest", "WEO:2026-04", "WEO:2025-10", "WEO:2024-10", "WEO"):
        try:
            u_db = (
                f"https://api.db.nomics.world/v22/series/IMF/{ds_code}"
                f"?dimensions=%7B%22weo-subject%22%3A%5B%22{codigo}%22%5D%7D&observations=1&limit=1000"
            )
            r_db = sess.get(u_db, timeout=24, headers={"Accept": "application/json"})
            if r_db.status_code != 200:
                continue
            docs = ((r_db.json() or {}).get("series") or {}).get("docs") or []
            hist_db: dict[str, dict[int, float]] = {}
            for doc in docs:
                dims = doc.get("dimensions") or {}
                iso3 = str(dims.get("weo-country") or str(doc.get("series_code") or "").split(".")[0]).upper()
                if len(iso3) != 3 or iso3 not in PAISES_BASE:
                    continue
                pers = doc.get("period") or []
                vals_d = doc.get("value") or []
                p_map: dict[int, float] = {}
                for p_s, v_s in zip(pers, vals_d):
                    try:
                        yr_d = int(str(p_s)[:4])
                        fv_d = _parse_num_m(v_s)
                        if fv_d is not None:
                            p_map[yr_d] = fv_d
                    except Exception:
                        continue
                if p_map:
                    hist_db[iso3] = {yr: val for yr, val in p_map.items() if 1995 <= yr <= ANO_ALVO_MACRO}
                for yr in anos_busca:
                    if yr in p_map:
                        out[iso3] = (p_map[yr], yr)
                        break
            if hist_db:
                with _HIST_IMF_LOCK:
                    _HIST_SERIES_IMF[codigo] = hist_db
            if out:
                return out
        except Exception:
            continue
    return out


def _fetch_wb_indicador(codigo: str) -> dict[str, tuple[float, int]]:
    out: dict[str, tuple[float, int]] = {}
    url = f"https://api.worldbank.org/v2/country/all/indicator/{codigo}?format=json&mrnev=1&per_page=400"
    try:
        sess = _get_http_session()
        r = sess.get(url, timeout=20)
        if r.status_code != 200:
            return out
        js = r.json()
        if not isinstance(js, list) or len(js) < 2 or not isinstance(js[1], list):
            return out
        for row in js[1]:
            if not isinstance(row, dict):
                continue
            iso3 = str(row.get("countryiso3code") or "").upper()
            if len(iso3) != 3 or iso3 not in PAISES_BASE:
                continue
            val = _parse_num_m(row.get("value"))
            if val is None:
                continue
            try:
                yr = int(str(row.get("date") or "0")[:4])
            except Exception:
                yr = 0
            if yr > 0:
                prev = out.get(iso3)
                if prev is None or yr > prev[1]:
                    out[iso3] = (val, yr)
    except Exception:
        pass
    return out


def _fetch_juros_bc() -> dict[str, tuple[float, int, bool, str]]:
    """Retorna {iso3: (taxa_aa, ano, eh_herdada, fonte)}."""
    out: dict[str, tuple[float, int, bool, str]] = {}
    sess = _get_http_session()
    eur_rate: float | None = None
    usd_rate: float | None = None

    # 1) Wikipedia Central Bank Interest Rates (cobertura ampla ~100 BCs)
    try:
        soup = _wiki_parse_soup("List_of_sovereign_states_by_central_bank_interest_rates")
        if soup is not None:
            for tbl in soup.find_all("table", class_="wikitable"):
                rows = tbl.find_all("tr")
                if not rows:
                    continue
                hdrs = [th.get_text(" ", strip=True).lower() for th in rows[0].find_all(["th", "td"])]
                if not any("rate" in h or "interest" in h for h in hdrs):
                    continue
                idx_pais = 0
                idx_rate = 1
                for i_h, h_txt in enumerate(hdrs):
                    if "country" in h_txt or "region" in h_txt or "union" in h_txt:
                        idx_pais = i_h
                    elif "rate" in h_txt:
                        idx_rate = i_h
                        break
                for tr in rows[1:]:
                    tds = tr.find_all(["td", "th"])
                    if len(tds) <= max(idx_pais, idx_rate):
                        continue
                    pais_txt = tds[idx_pais].get_text(" ", strip=True)
                    rate_val = _parse_num_m(tds[idx_rate].get_text(" ", strip=True))
                    if rate_val is None or abs(rate_val) > 250:
                        continue
                    pn = _norm_m(re.sub(r"\[.*?\]", "", pais_txt))
                    if "eurozone" in pn or "euro area" in pn or "european union" in pn:
                        eur_rate = rate_val
                    iso3 = resolver_iso3_pais(pais_txt)
                    if iso3 and iso3 not in out:
                        out[iso3] = (rate_val, ANO_ALVO_MACRO, False, "Wikipedia/BC")
                        if iso3 == "USA":
                            usd_rate = rate_val
    except Exception:
        pass

    # 2) BIS SDMX WS_CBPOL (oficiais ~38 grandes BCs + XM Eurozone)
    try:
        r_bis = sess.get(
            "https://stats.bis.org/api/v1/data/WS_CBPOL/M..?lastNObservations=1&format=csv",
            timeout=16,
            headers=HEADERS,
        )
        if r_bis.status_code == 200 and "OBS_VALUE" in r_bis.text:
            df_bis = pd.read_csv(pd.io.common.StringIO(r_bis.text))
            col_area = "REF_AREA" if "REF_AREA" in df_bis.columns else None
            if col_area and "OBS_VALUE" in df_bis.columns:
                mapa_iso2 = {tup[0]: i3 for i3, tup in PAISES_BASE.items()}
                for _, row_b in df_bis.iterrows():
                    ar = str(row_b.get(col_area) or "").strip().upper()
                    val_b = _parse_num_m(row_b.get("OBS_VALUE"))
                    if val_b is None:
                        continue
                    if ar == "XM":
                        eur_rate = val_b
                    elif ar in mapa_iso2:
                        iso3 = mapa_iso2[ar]
                        out[iso3] = (val_b, ANO_ALVO_MACRO, False, "BIS")
                        if iso3 == "USA":
                            usd_rate = val_b
    except Exception:
        pass

    # 3) Fallback WorldGovernmentBonds central bank rates
    if len(out) < 40:
        try:
            r_wgb = sess.get("https://www.worldgovernmentbonds.com/central-bank-rates/", timeout=15, headers=HEADERS)
            if r_wgb.status_code == 200:
                soup_w = BeautifulSoup(r_wgb.text, "lxml")
                for tr in soup_w.find_all("tr"):
                    tds = tr.find_all("td")
                    if len(tds) < 3:
                        continue
                    nome_p = tds[0].get_text(" ", strip=True)
                    val_r = _parse_num_m(tds[1].get_text(" ", strip=True))
                    if val_r is None:
                        continue
                    pn = _norm_m(nome_p)
                    if "euro" in pn and eur_rate is None:
                        eur_rate = val_r
                    iso3 = resolver_iso3_pais(nome_p)
                    if iso3 and iso3 not in out:
                        out[iso3] = (val_r, ANO_ALVO_MACRO, False, "WGB")
                        if iso3 == "USA" and usd_rate is None:
                            usd_rate = val_r
        except Exception:
            pass

    if usd_rate is None and "USA" in out:
        usd_rate = out["USA"][0]
    if eur_rate is not None:
        for iso3 in EUROZONA_ISO3 | {"AND", "MCO", "SMR", "MNE"}:
            out.setdefault(iso3, (eur_rate, ANO_ALVO_MACRO, True, "BCE (Zona Euro)*"))
    if usd_rate is not None:
        for iso3 in USD_DOLLARIZED_ISO3 - {"USA"}:
            out.setdefault(iso3, (usd_rate, ANO_ALVO_MACRO, True, "Fed (Dolarizado)*"))
    return out


def _fetch_damodaran_risco() -> tuple[dict[str, dict[str, str]], dict[str, float]]:
    """Fallback aberto NYU Stern (Damodaran): Ratings Moody's/S&P e Default Spread soberano em bps."""
    ratings_d: dict[str, dict[str, str]] = {}
    spread_d: dict[str, float] = {}
    sess = _get_http_session()
    re_md = re.compile(r"\b(Aaa|Aa[123]|A[123]|Baa[123]|Ba[123]|B[123]|Caa[123]|Ca|C)\b")
    try:
        r = sess.get("https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/ctryprem.html", timeout=20, headers=_WEB_HEADERS)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "lxml")
            for tr in soup.find_all("tr"):
                tds = tr.find_all("td")
                if len(tds) < 4:
                    continue
                iso3 = resolver_iso3_pais(tds[0].get_text(" ", strip=True))
                if not iso3:
                    continue
                md_t = re_md.search(tds[2].get_text(" ", strip=True))
                if md_t:
                    ratings_d.setdefault(iso3, {})["moodys"] = md_t.group(1)
                sp_raw = tds[3].get_text(" ", strip=True)
                if "%" in sp_raw:
                    v_pct = _parse_num_m(sp_raw)
                    if v_pct is not None and 0.0 <= v_pct <= 100.0:
                        spread_d[iso3] = round(v_pct * 100.0, 1)
    except Exception:
        pass
    return ratings_d, spread_d


def _fetch_ratings_soberanos() -> dict[str, dict[str, str]]:
    """Retorna {iso3: {'sp': ..., 'moodys': ..., 'fitch': ...}}."""
    out: dict[str, dict[str, str]] = {}
    sess = _get_http_session()
    re_rt = re.compile(r"\b(AAA|AA[+-]?|A[+-]?|BBB[+-]?|BB[+-]?|B[+-]?|CCC[+-]?|CC|C|SD|RD|DDD|DD|D|Aaa|Aa[123]|A[123]|Baa[123]|Ba[123]|B[123]|Caa[123]|Ca)\b")
    try:
        soup = _wiki_parse_soup("List_of_countries_by_credit_rating")
        if soup is not None:
            for tbl in soup.find_all("table", class_="wikitable"):
                rows = tbl.find_all("tr")
                if len(rows) < 5:
                    continue
                hdr_txt = " ".join(th.get_text(" ", strip=True).lower() for th in rows[0].find_all(["th", "td"]))
                agencia = None
                if "standard" in hdr_txt or "s&p" in hdr_txt:
                    agencia = "sp"
                elif "fitch" in hdr_txt:
                    agencia = "fitch"
                elif "moody" in hdr_txt:
                    agencia = "moodys"
                if not agencia:
                    cap = tbl.find("caption")
                    cap_t = cap.get_text(" ", strip=True).lower() if cap else ""
                    if "s&p" in cap_t or "standard" in cap_t:
                        agencia = "sp"
                    elif "fitch" in cap_t:
                        agencia = "fitch"
                    elif "moody" in cap_t:
                        agencia = "moodys"
                if not agencia:
                    continue
                for tr in rows[1:]:
                    tds = tr.find_all(["td", "th"])
                    if len(tds) < 2:
                        continue
                    iso3 = resolver_iso3_pais(tds[0].get_text(" ", strip=True))
                    if not iso3:
                        a_tag = tds[0].find("a")
                        if a_tag:
                            iso3 = resolver_iso3_pais(a_tag.get_text(" ", strip=True))
                    if not iso3:
                        continue
                    rt_raw = re.sub(r"\[.*?\]", "", tds[1].get_text(" ", strip=True)).strip()
                    m_rt = re_rt.search(rt_raw)
                    if m_rt:
                        out.setdefault(iso3, {})[agencia] = m_rt.group(1)
    except Exception:
        pass

    # Complemento via CountryEconomy e WorldGovernmentBonds
    if len(out) < 80:
        for url_r in ("https://countryeconomy.com/ratings", "https://www.worldgovernmentbonds.com/world-credit-ratings/"):
            try:
                r_w = sess.get(url_r, timeout=16, headers=_WEB_HEADERS)
                if r_w.status_code != 200:
                    continue
                soup_w = BeautifulSoup(r_w.text, "lxml")
                for tbl in soup_w.find_all("table"):
                    hdrs = [th.get_text(" ", strip=True).lower() for th in tbl.find_all("th")]
                    idx_sp, idx_md, idx_ft = 1, 2, 3
                    for i_h, h_t in enumerate(hdrs[:6]):
                        if "s&p" in h_t or "standard" in h_t:
                            idx_sp = i_h
                        elif "moody" in h_t:
                            idx_md = i_h
                        elif "fitch" in h_t:
                            idx_ft = i_h
                    for tr in tbl.find_all("tr"):
                        tds = tr.find_all("td")
                        if len(tds) < 4:
                            continue
                        iso3 = resolver_iso3_pais(tds[0].get_text(" ", strip=True))
                        if not iso3:
                            continue
                        reg = out.setdefault(iso3, {})
                        for idx_c, ag in ((idx_sp, "sp"), (idx_md, "moodys"), (idx_ft, "fitch")):
                            if ag not in reg and idx_c < len(tds):
                                m_c = re_rt.search(tds[idx_c].get_text(" ", strip=True))
                                if m_c:
                                    reg[ag] = m_c.group(1)
            except Exception:
                continue

    if len(out) < 70:
        dam_r, _ = _fetch_damodaran_risco()
        for iso3, d_reg in dam_r.items():
            out.setdefault(iso3, {}).update({k: v for k, v in d_reg.items() if k not in out.get(iso3, {})})
    return out


def _fetch_cds_5y() -> dict[str, tuple[float, bool]]:
    """Retorna {iso3: (spread_bps, eh_proxy_nyu)}."""
    out: dict[str, tuple[float, bool]] = {}
    sess = _get_http_session()
    for url_c in (
        "https://www.worldgovernmentbonds.com/sovereign-cds/",
        "https://www.investing.com/rates-bonds/world-cds",
    ):
        try:
            r = sess.get(url_c, timeout=18, headers=_WEB_HEADERS)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "lxml")
            for tr in soup.find_all("tr"):
                tds = tr.find_all("td")
                if len(tds) < 3:
                    continue
                raw_p = re.sub(r"\s*CDS.*$", "", tds[0].get_text(" ", strip=True), flags=re.I)
                iso3 = resolver_iso3_pais(raw_p) or resolver_iso3_pais(tds[1].get_text(" ", strip=True))
                if not iso3:
                    continue
                for td in tds[2:5]:
                    val = _parse_num_m(td.get_text(" ", strip=True))
                    if val is not None and 1.0 <= val <= 50000.0:
                        out.setdefault(iso3, (val, False))
                        break
            if len(out) >= 20:
                break
        except Exception:
            continue

    # Complemento NYU Stern Default Spread para paises sem CDS liquido acessivel
    _, dam_sp = _fetch_damodaran_risco()
    for iso3, sp_bps in dam_sp.items():
        if iso3 not in out and sp_bps > 0:
            out[iso3] = (sp_bps, True)
    return out


def _fetch_cambio_ytd_moedas(moedas: list[str]) -> dict[str, tuple[float, bool]]:
    """Retorna {CCY: (var_ytd_pct_vs_usd, eh_fixa)}. Positivo = moeda valorizou frente ao USD."""
    out: dict[str, tuple[float, bool]] = {"USD": (0.0, True)}
    for c_peg in USD_PEGGED_CCY:
        out[c_peg] = (0.0, True)
    sess = _get_http_session()

    # 1) Frankfurter (cobre ~30 principais moedas em 1 request desde 2026-01-01)
    try:
        r_f = sess.get(f"https://api.frankfurter.app/{ANO_ALVO_MACRO}-01-01..?base=USD", timeout=15)
        if r_f.status_code == 200:
            rates = (r_f.json() or {}).get("rates") or {}
            datas = sorted(rates.keys())
            if len(datas) >= 2:
                d_ini, d_fim = rates[datas[0]], rates[datas[-1]]
                for ccy, v_fim in d_fim.items():
                    v_ini = d_ini.get(ccy)
                    if v_ini and v_fim and float(v_fim) > 0:
                        # USD/CCY caiu => CCY valorizou frente ao USD
                        pct = ((float(v_ini) / float(v_fim)) - 1.0) * 100.0
                        out[ccy.upper()] = (pct, False)
    except Exception:
        pass

    # 2) Yahoo Finance em paralelo para demais moedas flutuantes
    faltantes = sorted({c.upper() for c in moedas if c and c.upper() not in out})

    def _one_yf_fx(ccy: str) -> tuple[str, float | None]:
        for sym, invert in ((f"{ccy}USD=X", False), (f"USD{ccy}=X", True)):
            try:
                u = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=ytd&interval=1d"
                r = sess.get(u, timeout=8, headers=HEADERS)
                if r.status_code != 200:
                    continue
                res = ((r.json() or {}).get("chart") or {}).get("result") or []
                if not res:
                    continue
                closes = (((res[0].get("indicators") or {}).get("quote") or [{}])[0].get("close")) or []
                vals = [float(x) for x in closes if x is not None and float(x) > 0]
                if len(vals) >= 2:
                    p0, p1 = vals[0], vals[-1]
                    pct = ((p0 / p1) - 1.0) * 100.0 if invert else ((p1 / p0) - 1.0) * 100.0
                    return ccy, pct
            except Exception:
                continue
        return ccy, None

    if faltantes:
        with ThreadPoolExecutor(max_workers=12) as ex:
            for ccy_r, pct_r in ex.map(_one_yf_fx, faltantes):
                if pct_r is not None:
                    out[ccy_r] = (pct_r, False)
    if "EUR" in out:
        eur_pct = out["EUR"][0]
        for c_ep in EUR_PEGGED_CCY:
            out.setdefault(c_ep, (eur_pct, True))
    return out


# Estrutura de divida publica (FMI Fiscal Monitor / OCDE / Tesouros Nacionais - ref. 2025/2026)
# Formato: iso3 -> (pct_int, pct_ext, pct_moeda_estr, prazo_medio_anos, venc_12m_pct, ano_ref, fonte)
_ESTRUTURA_DIVIDA_REF: dict[str, tuple[float, float, float, float | None, float | None, int, str]] = {
    "USA": (70.0, 30.0, 0.0, 5.9, 28.5, 2025, "US Treasury / FMI"),
    "JPN": (99.8, 0.2, 0.0, 9.1, 14.8, 2025, "MoF Japan / FMI"),
    "DEU": (52.0, 48.0, 0.0, 7.6, 15.2, 2025, "Bundesbank / Eurostat"),
    "FRA": (48.0, 52.0, 0.0, 8.5, 13.4, 2025, "AFT / Eurostat"),
    "ITA": (72.5, 27.5, 0.2, 7.0, 14.9, 2025, "MEF / Eurostat"),
    "ESP": (57.0, 43.0, 0.1, 7.9, 13.8, 2025, "Tesoro / Eurostat"),
    "GBR": (69.5, 30.5, 0.0, 13.8, 7.9, 2025, "UK DMO / ONS"),
    "CAN": (98.0, 2.0, 2.0, 6.2, 21.0, 2025, "Bank of Canada"),
    "AUS": (68.0, 32.0, 0.0, 6.8, 12.0, 2025, "AOFM"),
    "KOR": (99.0, 1.0, 1.0, 12.1, 8.5, 2025, "MOEF Korea"),
    "CHN": (97.5, 2.5, 1.8, 6.7, 15.0, 2025, "FMI / Arslanalp-Tsuda"),
    "IND": (94.8, 5.2, 4.5, 12.2, 6.8, 2025, "RBI / FMI"),
    "BRA": (95.4, 4.6, 4.6, 4.1, 17.8, 2026, "Tesouro Nacional"),
    "MEX": (83.5, 16.5, 16.2, 7.8, 10.5, 2025, "SHCP / FMI"),
    "ARG": (47.3, 52.7, 68.5, 7.4, 14.2, 2025, "Secretaria Finanzas / FMI"),
    "CHL": (65.0, 35.0, 34.0, 10.4, 7.5, 2025, "Hacienda Chile"),
    "COL": (64.0, 36.0, 35.0, 8.9, 8.2, 2025, "MinHacienda"),
    "PER": (54.0, 46.0, 44.0, 11.5, 5.4, 2025, "MEF Peru"),
    "URY": (46.0, 54.0, 51.0, 12.8, 6.1, 2025, "MEF Uruguay"),
    "TUR": (48.7, 51.3, 55.8, 3.6, 23.5, 2025, "TR Treasury"),
    "ZAF": (88.5, 11.5, 11.2, 11.4, 8.1, 2025, "National Treasury SA"),
    "IDN": (71.5, 28.5, 26.8, 8.1, 9.6, 2025, "MoF Indonesia"),
    "THA": (98.2, 1.8, 1.5, 9.0, 9.2, 2025, "PDMO Thailand"),
    "MYS": (97.2, 2.8, 2.8, 8.6, 9.5, 2025, "BNM / FMI"),
    "PHL": (68.5, 31.5, 30.8, 8.0, 8.8, 2025, "BTr Philippines"),
    "POL": (76.0, 24.0, 23.0, 4.5, 15.8, 2025, "MinFin Poland"),
    "HUN": (72.0, 28.0, 27.5, 6.1, 14.5, 2025, "AKK Hungary"),
    "CZE": (91.0, 9.0, 8.8, 6.3, 13.0, 2025, "MFCR"),
    "ROU": (48.0, 52.0, 51.5, 7.1, 12.1, 2025, "MinFin Romania"),
    "CHE": (95.0, 5.0, 0.0, 10.6, 8.0, 2025, "FFA Switzerland"),
    "SWE": (86.0, 14.0, 12.0, 5.1, 18.0, 2025, "Riksgalden"),
    "NOR": (88.0, 12.0, 0.0, 4.9, 14.0, 2025, "Norges Bank"),
    "DNK": (84.0, 16.0, 5.0, 7.5, 11.0, 2025, "Nationalbanken"),
    "NLD": (58.0, 42.0, 0.0, 8.1, 14.5, 2025, "DSTA / Eurostat"),
    "BEL": (51.0, 49.0, 0.0, 10.2, 11.2, 2025, "Belgian Debt Agency"),
    "AUT": (45.0, 55.0, 0.0, 11.3, 10.0, 2025, "OeBFA / Eurostat"),
    "PRT": (56.0, 44.0, 0.0, 7.4, 12.5, 2025, "IGCP / Eurostat"),
    "GRC": (28.0, 72.0, 0.0, 18.8, 4.5, 2025, "PDMA / Eurostat"),
    "IRL": (42.0, 58.0, 0.0, 10.5, 9.0, 2025, "NTMA"),
    "FIN": (46.0, 54.0, 0.0, 7.7, 13.5, 2025, "State Treasury FI"),
    "ISR": (84.0, 16.0, 15.5, 6.5, 12.0, 2025, "MinFin Israel"),
    "SAU": (59.0, 41.0, 39.5, 9.2, 7.0, 2025, "NDMC Saudi"),
    "ARE": (55.0, 45.0, 45.0, 8.4, 8.0, 2025, "FMI"),
    "QAT": (48.0, 52.0, 52.0, 8.0, 8.5, 2025, "FMI"),
    "SGP": (98.0, 2.0, 0.0, 7.2, 16.0, 2025, "MAS"),
    "HKG": (96.0, 4.0, 2.0, 5.5, 18.0, 2025, "HKMA"),
    "TWN": (99.5, 0.5, 0.0, 9.8, 8.5, 2025, "MoF Taiwan"),
    "RUS": (85.0, 15.0, 14.5, 6.8, 11.0, 2025, "MinFin / FMI"),
    "EGY": (74.0, 26.0, 26.0, 3.2, 34.0, 2025, "MoF Egypt / FMI"),
    "NGA": (62.0, 38.0, 38.0, 7.5, 16.0, 2025, "DMO Nigeria"),
    "SLV": (44.0, 56.0, 100.0, 9.5, 10.5, 2025, "FMI (Dolarizado)"),
    "HTI": (85.4, 14.6, 14.6, None, None, 2025, "FMI"),
}

_RATING_ESCALA_SP = {
    "AAA": 21, "AA+": 20, "AA": 19, "AA-": 18,
    "A+": 17, "A": 16, "A-": 15,
    "BBB+": 14, "BBB": 13, "BBB-": 12,
    "BB+": 11, "BB": 10, "BB-": 9,
    "B+": 8, "B": 7, "B-": 6,
    "CCC+": 5, "CCC": 4, "CCC-": 3,
    "CC": 2, "C": 1.5, "SD": 1, "RD": 1, "DDD": 1, "DD": 1, "D": 1,
}
_RATING_ESCALA_MD = {
    "Aaa": 21, "Aa1": 20, "Aa2": 19, "Aa3": 18,
    "A1": 17, "A2": 16, "A3": 15,
    "Baa1": 14, "Baa2": 13, "Baa3": 12,
    "Ba1": 11, "Ba2": 10, "Ba3": 9,
    "B1": 8, "B2": 7, "B3": 6,
    "Caa1": 5, "Caa2": 4, "Caa3": 3,
    "Ca": 2, "C": 1,
}


def _score_rating_soberano(reg: dict[str, str]) -> float | None:
    vals: list[float] = []
    for ag in ("sp", "fitch"):
        rt = reg.get(ag)
        if rt and rt.upper() in _RATING_ESCALA_SP:
            vals.append(float(_RATING_ESCALA_SP[rt.upper()]))
    md = reg.get("moodys")
    if md and md in _RATING_ESCALA_MD:
        vals.append(float(_RATING_ESCALA_MD[md]))
    return (sum(vals) / len(vals)) if vals else None


COLUNAS_MACRO: list[dict[str, str]] = [
    {"k": "pais", "lbl": "País (Moeda)", "grp": "Base", "tp": "txt", "desc": "Nome do país e código da moeda oficial. Importante para identificar a jurisdição e o risco cambial associado."},
    {"k": "pib_total", "lbl": "PIB Total<br>(US$)", "grp": "Macro", "tp": "num", "desc": "Produto Interno Bruto nominal em dólares. Mede o tamanho absoluto da economia e seu peso no comércio e fluxos de capital globais."},
    {"k": "pib_pc", "lbl": "PIB per Capita<br>(US$)", "grp": "Macro", "tp": "num", "desc": "PIB dividido pela população. Indica o nível médio de renda, produtividade e capacidade tributária do país."},
    {"k": "regime", "lbl": "Regime Cambial /<br>Monetário", "grp": "Macro", "tp": "txt", "desc": "Como o país conduz moeda e juros (flutuante com metas de inflação, câmbio fixo/peg ou dolarizado). Define o grau de autonomia monetária e vulnerabilidade a choques externos."},
    {"k": "pib_2026", "lbl": "PIB Atual<br>(%)", "grp": "Macro", "tp": "num", "desc": "Crescimento real anual do PIB (descontada a inflação). Mostra o dinamismo econômico e ajuda a sustentar arrecadação e reduzir a relação dívida/PIB."},
    {"k": "desemprego", "lbl": "Taxa de<br>Desemprego (%)", "grp": "Macro", "tp": "num", "desc": "Percentual da força de trabalho desocupada. Sinaliza folga ou aperto no mercado de trabalho, pressão salarial e risco social/político."},
    {"k": "informalidade", "lbl": "Taxa de<br>Informalidade (%)", "grp": "Macro", "tp": "num", "desc": "Parcela dos trabalhadores sem vínculo formal. Alta informalidade reduz a base de arrecadação de impostos e previdência e limita a produtividade."},
    {"k": "inflacao", "lbl": "Inflação<br>Atual (%)", "grp": "Macro", "tp": "num", "desc": "Variação anual dos preços ao consumidor (CPI). Inflação alta corrói o poder de compra, exige juros maiores e pressiona o câmbio."},
    {"k": "juros", "lbl": "Juros atuais<br>(% a.a.)", "grp": "Monetario", "tp": "num", "desc": "Taxa básica definida pelo Banco Central. É o principal instrumento para controlar a inflação e influencia diretamente o custo da dívida e o câmbio."},
    {"k": "juro_real", "lbl": "Juro Real<br>(% a.a.)", "grp": "Monetario", "tp": "num", "desc": "Juro nominal descontada a inflação (fórmula de Fisher). Mede o verdadeiro aperto monetário, a atratividade para capital estrangeiro e o peso real sobre a dívida."},
    {"k": "primario", "lbl": "Primário<br>(% PIB)", "grp": "Fiscal", "tp": "num", "desc": "Receitas menos despesas do governo antes do pagamento de juros da dívida. Mostra se as contas públicas geram superávit para amortizar ou conter o endividamento."},
    {"k": "desp_juros", "lbl": "Despesa c/ Juros<br>(% PIB)", "grp": "Fiscal", "tp": "num", "desc": "Quanto do PIB é consumido apenas com juros da dívida pública. Quanto maior, menor o espaço no orçamento para investimentos e maior a bola de neve fiscal."},
    {"k": "nominal", "lbl": "Nominal<br>(% PIB)", "grp": "Fiscal", "tp": "num", "desc": "Resultado fiscal total (Primário menos Juros). Indica a necessidade real de financiamento do governo e o ritmo de crescimento da dívida."},
    {"k": "divida_pib", "lbl": "Dívida/PIB<br>(%)", "grp": "Fiscal", "tp": "num", "desc": "Dívida pública bruta em proporção do PIB. Principal termômetro de solvência soberana e capacidade de enfrentar crises sem crise fiscal."},
    {"k": "dif_rg", "lbl": "Diferencial<br>r - g", "grp": "Fiscal", "tp": "num", "desc": "Diferença entre o custo real da dívida (r) e o crescimento real do PIB (g). Quando r > g (positivo), a dívida tende a crescer sozinha e exige superávit primário para estabilizar."},
    {"k": "div_int_ext", "lbl": "Dívida:<br>Int. / Ext.", "grp": "Divida", "tp": "num", "desc": "Divisão da dívida pública entre credores internos e externos. Alta parcela externa expõe o país a fugas de capital e crises cambiais."},
    {"k": "div_moeda_estr", "lbl": "Dívida Moeda<br>Estrangeira (%)", "grp": "Divida", "tp": "num", "desc": "Percentual da dívida atrelado a moedas fortes (ex.: USD/EUR). Se a moeda local desvalorizar, essa dívida salta automaticamente (descasamento cambial)."},
    {"k": "prazo_venc", "lbl": "Prazo Médio /<br>Venc. 12m", "grp": "Divida", "tp": "num", "desc": "Prazo médio de vencimento (anos) e parcela que vence em até 12 meses. Prazos curtos e vencimentos altos aumentam o risco de rolagem em momentos de estresse."},
    {"k": "conta_corrente", "lbl": "Conta Corrente<br>(% PIB)", "grp": "Externo", "tp": "num", "desc": "Saldo das transações externas (balança comercial + serviços + rendas). Déficits elevados tornam o país dependente de financiamento externo."},
    {"k": "cambio_ytd", "lbl": "Câmbio YTD<br>vs USD", "grp": "Externo", "tp": "num", "desc": "Valorização (+) ou desvalorização (-) da moeda local frente ao dólar no ano corrente. Reflete confiança externa, diferencial de juros e termos de troca."},
    {"k": "reservas_pib", "lbl": "Reservas/PIB<br>(%)", "grp": "Externo", "tp": "num", "desc": "Reservas internacionais do Banco Central em % do PIB. Funciona como colchão de liquidez contra ataques especulativos e crises externas."},
    {"k": "reservas_imp", "lbl": "Reservas<br>(Meses Imp.)", "grp": "Externo", "tp": "num", "desc": "Quantos meses de importações as reservas cobrem sem entrada de dólares. O padrão clássico de segurança do FMI é acima de 3 meses."},
    {"k": "reservas_cp", "lbl": "Reservas / Dív.<br>Ext. Curto Prazo", "grp": "Externo", "tp": "num", "desc": "Razão entre reservas e dívida externa com vencimento em até 12 meses (regra Guidotti-Greenspan >= 1,0x). Mede se o país sobrevive 1 ano sem rolar dívida externa."},
    {"k": "rating", "lbl": "Rating Soberano<br>(S&P / Moody's / Fitch)", "grp": "Risco", "tp": "num", "desc": "Nota de risco de crédito das 3 grandes agências (Grau de Investimento >= BBB-/Baa3). Define o custo de captação e acesso de fundos institucionais globais."},
    {"k": "cds_5y", "lbl": "CDS 5 anos (bps)<br>/ Spread EMBI", "grp": "Risco", "tp": "num", "desc": "Prêmio de risco soberano em pontos-base (100 bps = 1% a.a.) para seguro contra calote em 5 anos (ou default spread*). Mede a percepção imediata do mercado sobre risco país."},
]

VISOES_COLUNAS_MACRO: dict[str, list[str]] = {
    "Todas (25)": [c["k"] for c in COLUNAS_MACRO],
    "Resumo": [
        "pais", "primario", "nominal", "divida_pib", "div_int_ext",
        "reservas_pib", "pib_2026", "cambio_ytd", "inflacao", "juros", "juro_real", "rating",
    ],
    "Fiscal & Dívida": [
        "pais", "primario", "desp_juros", "nominal", "divida_pib", "dif_rg",
        "div_int_ext", "div_moeda_estr", "prazo_venc", "rating", "cds_5y",
    ],
    "Monetário & Macro": [
        "pais", "pib_total", "pib_pc", "regime", "pib_2026",
        "desemprego", "informalidade", "inflacao", "juros", "juro_real", "cambio_ytd",
    ],
    "Externo & Risco": [
        "pais", "conta_corrente", "cambio_ytd", "reservas_pib", "reservas_imp",
        "reservas_cp", "div_int_ext", "div_moeda_estr", "rating", "cds_5y",
    ],
}


def _fmt_br_num(v: float | None, casas: int = 1, sinal: bool = False, suf: str = "") -> str:
    if v is None:
        return "—"
    fmt = f"{v:+.{casas}f}" if sinal else f"{v:.{casas}f}"
    fmt = fmt.replace(".", ",")
    return f"{fmt}{suf}"


def _fmt_usd_compacto(usd_val: float | None) -> str:
    if usd_val is None or usd_val <= 0:
        return "—"
    if usd_val >= 1e12:
        return f"${usd_val / 1e12:.2f} Tri".replace(".", ",")
    if usd_val >= 1e9:
        return f"${usd_val / 1e9:.1f} Bi".replace(".", ",")
    if usd_val >= 1e6:
        return f"${usd_val / 1e6:.0f} Mi".replace(".", ",")
    return f"${usd_val:,.0f}".replace(",", ".")


def _mk_cell(txt: str, sort_val, tip: str, ano: int | None = None, cls: str = "", html_txt: str | None = None) -> dict:
    ano_dif = (ano is not None and ano > 0 and ano < ANO_ALVO_MACRO)
    return {
        "txt": txt,
        "html": html_txt if html_txt is not None else txt,
        "sort": sort_val,
        "tip": tip,
        "ano": ano,
        "fora_ano": ano_dif,
        "cls": cls,
    }


def carregar_macro_global(forcar: bool = False, on_step=None) -> dict:
    if not forcar:
        cached = obter_macro_global_cache()
        if cached is not None:
            return cached

    tarefas_imf = {
        "imf_gdp": "NGDPD",
        "imf_gdppc": "NGDPDPC",
        "imf_gdp_g": "NGDP_RPCH",
        "imf_unemp": "LUR",
        "imf_cpi": "PCPIPCH",
        "imf_cpi_eop": "PCPIEPCH",
        "imf_prim": "GGXONLB_NGDP",
        "imf_nom": "GGXCNL_NGDP",
        "imf_debt": "GGXWDG_NGDP",
        "imf_ca": "BCA_NGDPD",
    }
    tarefas_wb = {
        "wb_gdp": "NY.GDP.MKTP.CD",
        "wb_gdppc": "NY.GDP.PCAP.CD",
        "wb_gdp_g": "NY.GDP.MKTP.KD.ZG",
        "wb_unemp": "SL.UEM.TOTL.ZS",
        "wb_inf": "SL.ISV.IFRM.ZS",
        "wb_cpi": "FP.CPI.TOTL.ZG",
        "wb_nom": "GC.NLD.TOTL.GD.ZS",
        "wb_debt": "GC.DOD.TOTL.GD.ZS",
        "wb_int_exp": "GC.XPN.INTP.ZS",
        "wb_exp_gdp": "GC.XPN.TOTL.GD.ZS",
        "wb_res_usd": "FI.RES.TOTL.CD",
        "wb_res_mo": "FI.RES.TOTL.MO",
        "wb_st_res": "DT.DOD.DSTC.IR.ZS",
        "wb_ext_pub": "DT.DOD.DPPG.CD",
        "wb_st_ext": "DT.DOD.DSTC.DT.ZS",
        "wb_ca": "BN.CAB.XOKA.GD.ZS",
    }
    res_map: dict[str, dict] = {}
    moedas_todas = [t[3] for t in PAISES_BASE.values()]
    etapas_prog = {
        "FMI": [0, len(tarefas_imf)],
        "Banco Mundial": [0, len(tarefas_wb)],
        "BCs/Ratings/CDS": [0, 3],
        "Câmbio": [0, 1],
    }
    total_tarefas = len(tarefas_imf) + len(tarefas_wb) + 4
    feitos = 0
    if on_step:
        try:
            on_step(0, total_tarefas, etapas_prog)
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=14) as ex:
        futs = {}
        for k_i, cod_i in tarefas_imf.items():
            futs[ex.submit(_fetch_imf_indicador, cod_i)] = (k_i, "FMI")
        for k_w, cod_w in tarefas_wb.items():
            futs[ex.submit(_fetch_wb_indicador, cod_w)] = (k_w, "Banco Mundial")
        futs[ex.submit(_fetch_juros_bc)] = ("juros_bc", "BCs/Ratings/CDS")
        futs[ex.submit(_fetch_ratings_soberanos)] = ("ratings", "BCs/Ratings/CDS")
        futs[ex.submit(_fetch_cds_5y)] = ("cds_5y", "BCs/Ratings/CDS")
        futs[ex.submit(_fetch_cambio_ytd_moedas, moedas_todas)] = ("cambio_ytd", "Câmbio")

        for fut in as_completed(futs):
            chave, grp_et = futs[fut]
            try:
                res_map[chave] = fut.result()
            except Exception:
                res_map[chave] = {}
            feitos += 1
            etapas_prog[grp_et][0] += 1
            if on_step:
                try:
                    on_step(feitos, total_tarefas, etapas_prog)
                except Exception:
                    pass

    juros_map = res_map.get("juros_bc") or {}
    ratings_map = res_map.get("ratings") or {}
    cds_map = res_map.get("cds_5y") or {}
    fx_map = res_map.get("cambio_ytd") or {}

    def _pick(chave_imf: str, chave_wb: str | None, iso3: str, mult_imf: float = 1.0) -> tuple[float | None, int | None, str]:
        d_i = (res_map.get(chave_imf) or {}).get(iso3)
        if d_i is not None:
            return d_i[0] * mult_imf, d_i[1], f"FMI WEO ({d_i[1]})"
        if chave_wb:
            d_w = (res_map.get(chave_wb) or {}).get(iso3)
            if d_w is not None:
                return d_w[0], d_w[1], f"Banco Mundial ({d_w[1]})"
        return None, None, "Sem dado oficial aberto"

    linhas: list[dict] = []
    for iso3, (iso2, nome_pt, nome_en, moeda, regiao, regime) in sorted(PAISES_BASE.items(), key=lambda x: x[1][1]):
        pib_usd, ano_pib, f_pib = _pick("imf_gdp", "wb_gdp", iso3, mult_imf=1e9)
        pib_pc, ano_pc, f_pc = _pick("imf_gdppc", "wb_gdppc", iso3)
        pib_g, ano_g, f_g = _pick("imf_gdp_g", "wb_gdp_g", iso3)
        desemp, ano_des, f_des = _pick("imf_unemp", "wb_unemp", iso3)
        inf_d = (res_map.get("wb_inf") or {}).get(iso3)
        informal, ano_inf = (inf_d[0], inf_d[1]) if inf_d else (None, None)

        infl, ano_infl, f_infl = _pick("imf_cpi", None, iso3)
        if infl is None:
            infl, ano_infl, f_infl = _pick("imf_cpi_eop", "wb_cpi", iso3)

        prim, ano_prim, f_prim = _pick("imf_prim", None, iso3)
        nom, ano_nom, f_nom = _pick("imf_nom", "wb_nom", iso3)
        div_pib, ano_div, f_div = _pick("imf_debt", "wb_debt", iso3)
        ca, ano_ca, f_ca = _pick("imf_ca", "wb_ca", iso3)

        # Juros do BC
        jur_t = juros_map.get(iso3)
        juro_val, ano_jur, jur_herd, f_jur = jur_t if jur_t else (None, None, False, "Sem BC/dado aberto")

        # Juro Real (Fisher)
        juro_real = None
        if juro_val is not None and infl is not None and (1.0 + infl / 100.0) > 0.05:
            juro_real = (((1.0 + juro_val / 100.0) / (1.0 + infl / 100.0)) - 1.0) * 100.0
        elif juro_val is not None and infl is not None:
            juro_real = juro_val - infl

        # Despesa com Juros (% PIB): Primario - Nominal (identidade fiscal) ou fallback WB
        desp_juros = None
        ano_dj = None
        f_dj = ""
        if prim is not None and nom is not None:
            desp_juros = prim - nom
            ano_dj = ano_prim if ano_prim == ano_nom else min(a for a in (ano_prim, ano_nom) if a)
            f_dj = f"Identidade Fiscal FMI: Primário ({_fmt_br_num(prim, 2, True)}%) − Nominal ({_fmt_br_num(nom, 2, True)}%)"
        else:
            w_ie = (res_map.get("wb_int_exp") or {}).get(iso3)
            w_eg = (res_map.get("wb_exp_gdp") or {}).get(iso3)
            if w_ie and w_eg:
                desp_juros = (w_ie[0] * w_eg[0]) / 100.0
                ano_dj = min(w_ie[1], w_eg[1])
                f_dj = f"Banco Mundial ({ano_dj}): Juros % Desp × Desp % PIB"
                if prim is None and nom is not None:
                    prim = nom + desp_juros
                    ano_prim = min(a for a in (ano_nom, ano_dj) if a)
                    f_prim = f"Identidade Fiscal WB ({ano_prim}): Nominal + Desp. Juros"

        # Diferencial r - g (ponto porcentual): r_real_implicito (DespJuros/Divida deflacionado) - g_real
        dif_rg = None
        ano_rg = None
        tip_rg = "Sem base suficiente para calcular r − g"
        if pib_g is not None:
            r_real_uso = None
            origem_r = ""
            if desp_juros is not None and div_pib is not None and div_pib > 1.0 and infl is not None and (1.0 + infl / 100.0) > 0.05:
                r_nom_imp = (desp_juros / div_pib) * 100.0
                r_real_uso = (((1.0 + r_nom_imp / 100.0) / (1.0 + infl / 100.0)) - 1.0) * 100.0
                ano_rg = min(a for a in (ano_dj, ano_div, ano_infl, ano_g) if a)
                origem_r = f"r implícito real = {r_real_uso:.2f}% (Juros/Dívida={r_nom_imp:.2f}% deflacionado por Inflação {infl:.1f}%)"
            elif juro_real is not None:
                r_real_uso = juro_real
                ano_rg = min(a for a in (ano_jur, ano_infl, ano_g) if a)
                origem_r = f"r (Juro Real) = {r_real_uso:.2f}%"
            if r_real_uso is not None:
                dif_rg = r_real_uso - pib_g
                tip_rg = f"Cálculo: r − g = ({origem_r}) − g (PIB Real={pib_g:.2f}%)"

        # Reservas
        res_usd_d = (res_map.get("wb_res_usd") or {}).get(iso3)
        res_pib = None
        ano_rp = None
        if res_usd_d and pib_usd and pib_usd > 0:
            res_pib = (res_usd_d[0] / pib_usd) * 100.0
            ano_rp = res_usd_d[1]
        res_mo_d = (res_map.get("wb_res_mo") or {}).get(iso3)
        res_mo, ano_rmo = (res_mo_d[0], res_mo_d[1]) if res_mo_d else (None, None)
        res_cp_d = (res_map.get("wb_st_res") or {}).get(iso3)
        res_cp = (100.0 / res_cp_d[0]) if (res_cp_d and res_cp_d[0] > 0) else None
        ano_rcp = res_cp_d[1] if res_cp_d else None

        # Estrutura da divida (Int/Ext, Moeda Estrangeira, Prazo/Venc 12m)
        ref_est = _ESTRUTURA_DIVIDA_REF.get(iso3)
        pct_int = pct_ext = pct_fx = prazo_m = venc_12m = None
        ano_est = None
        fonte_est = ""
        if ref_est:
            pct_int, pct_ext, pct_fx, prazo_m, venc_12m, ano_est, fonte_est = ref_est
        else:
            ext_pub_d = (res_map.get("wb_ext_pub") or {}).get(iso3)
            if ext_pub_d and div_pib and pib_usd and div_pib > 0 and pib_usd > 0:
                div_tot_usd = (div_pib / 100.0) * pib_usd
                if div_tot_usd > 0:
                    pct_ext = max(0.0, min(100.0, (ext_pub_d[0] / div_tot_usd) * 100.0))
                    pct_int = 100.0 - pct_ext
                    pct_fx = pct_ext
                    ano_est = ext_pub_d[1]
                    fonte_est = f"Banco Mundial IDS ({ano_est}): Dív. Pública Externa / Dív. Total FMI"
            st_ext_d = (res_map.get("wb_st_ext") or {}).get(iso3)
            if st_ext_d:
                venc_12m = st_ext_d[0]
                if ano_est is None:
                    ano_est = st_ext_d[1]

        # Cambio YTD
        fx_t = fx_map.get(moeda)
        fx_pct, fx_fixa = fx_t if fx_t else (None, False)
        if iso3 in USD_DOLLARIZED_ISO3:
            fx_pct, fx_fixa = 0.0, True

        # Rating & CDS
        reg_rt = ratings_map.get(iso3) or {}
        rt_score = _score_rating_soberano(reg_rt)
        cds_t = cds_map.get(iso3)
        cds_val, cds_proxy = cds_t if isinstance(cds_t, (tuple, list)) else (cds_t, False)

        grupos = {"Todos"}
        if iso3 in G20_ISO3:
            grupos.add("G20")
        if iso3 in BRICS_ISO3:
            grupos.add("BRICS")
        if iso3 in LATAM_ISO3:
            grupos.add("América Latina")
        if iso3 in SUDAMERICA_ISO3 or regiao == "América do Sul":
            grupos.add("América do Sul")
        if iso3 in AM_NORTE_ISO3 or regiao == "América do Norte":
            grupos.add("América do Norte")
        if iso3 in AM_CENTRAL_CARIBE_ISO3 or "Central" in regiao:
            grupos.add("América Central/Caribe")
        if "Europa" in regiao:
            grupos.add("Europa")
        if "Ásia" in regiao:
            grupos.add("Ásia")
        if "Oriente Médio" in regiao:
            grupos.add("Oriente Médio")
        if "África" in regiao:
            grupos.add("África")
        if "Oceania" in regiao:
            grupos.add("Oceania")
        if iso3 in EUROZONA_ISO3:
            grupos.add("Zona do Euro")
        if iso3 in EMERGENTES_ISO3:
            grupos.add("Emergentes")
        if iso3 in DESENVOLVIDOS_ISO3:
            grupos.add("Desenvolvidos")

        # Formatacao celulas
        rt_txt = " / ".join([reg_rt.get("sp") or "—", reg_rt.get("moodys") or "—", reg_rt.get("fitch") or "—"]) if reg_rt else "—"
        div_ie_html = f"{_fmt_br_num(pct_int, 1, suf='%')} /<br>{_fmt_br_num(pct_ext, 1, suf='%')}" if pct_int is not None else "—"
        div_ie_txt = f"{_fmt_br_num(pct_int, 1, suf='%')} / {_fmt_br_num(pct_ext, 1, suf='%')}" if pct_int is not None else "—"
        pv_html = f"{_fmt_br_num(prazo_m, 1, suf=' a') if prazo_m is not None else '—'} /<br>{_fmt_br_num(venc_12m, 1, suf='%') if venc_12m is not None else '—'}" if (prazo_m is not None or venc_12m is not None) else "—"
        pv_txt = f"{_fmt_br_num(prazo_m, 1, suf=' a') if prazo_m is not None else '—'} / {_fmt_br_num(venc_12m, 1, suf='%') if venc_12m is not None else '—'}" if (prazo_m is not None or venc_12m is not None) else "—"

        celulas = {
            "pais": _mk_cell(
                f"{nome_pt} ({moeda})", nome_pt,
                f"{nome_pt} ({nome_en}) | ISO3: {iso3} | Moeda: {moeda} | Região: {regiao}",
                html_txt=f"<b>{nome_pt}</b><br><span class='mg-sub'>({moeda})</span>",
            ),
            "pib_total": _mk_cell(_fmt_usd_compacto(pib_usd), pib_usd, f"PIB Nominal {ano_pib or ''} — {f_pib}", ano_pib),
            "pib_pc": _mk_cell(f"${pib_pc:,.0f}".replace(",", ".") if pib_pc else "—", pib_pc, f"PIB per Capita {ano_pc or ''} — {f_pc}", ano_pc),
            "regime": _mk_cell(regime, regime, f"Classificação cambial/monetária (FMI AREAER): {regime}"),
            "pib_2026": _mk_cell(_fmt_br_num(pib_g, 1, True, "%"), pib_g, f"Crescimento Real do PIB ({ano_g or ''}) — {f_g}", ano_g, "pos" if (pib_g or 0) > 0 else ("neg" if (pib_g or 0) < 0 else "")),
            "desemprego": _mk_cell(_fmt_br_num(desemp, 1, False, "%"), desemp, f"Taxa de Desemprego ({ano_des or ''}) — {f_des}", ano_des),
            "informalidade": _mk_cell(_fmt_br_num(informal, 1, False, "%"), informal, f"Emprego Informal ({ano_inf or ''}) — Banco Mundial / OIT", ano_inf),
            "inflacao": _mk_cell(_fmt_br_num(infl, 1, False, "%"), infl, f"Inflação CPI média ({ano_infl or ''}) — {f_infl}", ano_infl),
            "juros": _mk_cell(
                _fmt_br_num(juro_val, 2, False, "%" + ("*" if jur_herd else "")),
                juro_val, f"Taxa básica do Banco Central ({f_jur})", ano_jur,
            ),
            "juro_real": _mk_cell(
                _fmt_br_num(juro_real, 2, True, "%"),
                juro_real,
                f"Fisher: (1 + Juro { _fmt_br_num(juro_val, 2, suf='%') }) / (1 + Inflação { _fmt_br_num(infl, 1, suf='%') }) − 1",
                ano_infl,
                "pos" if (juro_real or 0) > 0 else ("neg" if (juro_real or 0) < 0 else ""),
            ),
            "primario": _mk_cell(_fmt_br_num(prim, 2, True, "%"), prim, f"Resultado Primário % PIB ({ano_prim or ''}) — {f_prim}", ano_prim, "pos" if (prim or 0) > 0 else ("neg" if (prim or 0) < 0 else "")),
            "desp_juros": _mk_cell(_fmt_br_num(desp_juros, 2, False, "%"), desp_juros, f_dj or "Sem dado", ano_dj),
            "nominal": _mk_cell(_fmt_br_num(nom, 1, True, "%"), nom, f"Resultado Nominal % PIB ({ano_nom or ''}) — {f_nom}", ano_nom, "pos" if (nom or 0) > 0 else ("neg" if (nom or 0) < 0 else "")),
            "divida_pib": _mk_cell(_fmt_br_num(div_pib, 1, False, "%"), div_pib, f"Dívida Bruta do Governo Geral % PIB ({ano_div or ''}) — {f_div}", ano_div),
            "dif_rg": _mk_cell(_fmt_br_num(dif_rg, 2, True, " p.p."), dif_rg, tip_rg, ano_rg, "neg" if (dif_rg or 0) > 0 else ("pos" if (dif_rg or 0) < 0 else "")),
            "div_int_ext": _mk_cell(div_ie_txt, pct_ext, f"Dívida Interna / Externa ({ano_est or ''}) — {fonte_est or 'Sem dado'}", ano_est, html_txt=div_ie_html),
            "div_moeda_estr": _mk_cell(_fmt_br_num(pct_fx, 1, False, "%"), pct_fx, f"Parcela da dívida em moeda estrangeira ({ano_est or ''}) — {fonte_est or 'Sem dado'}", ano_est),
            "prazo_venc": _mk_cell(pv_txt, prazo_m if prazo_m is not None else venc_12m, f"Prazo médio (anos) / Vencimentos em 12 meses ou curto prazo ({ano_est or ''}) — {fonte_est or 'WB IDS'}", ano_est, html_txt=pv_html),
            "conta_corrente": _mk_cell(_fmt_br_num(ca, 1, True, "%"), ca, f"Saldo em Conta Corrente % PIB ({ano_ca or ''}) — {f_ca}", ano_ca, "pos" if (ca or 0) > 0 else ("neg" if (ca or 0) < 0 else "")),
            "cambio_ytd": _mk_cell(_fmt_br_num(fx_pct, 1, True, "%" + ("*" if fx_fixa else "")), fx_pct, f"Variação YTD {ANO_ALVO_MACRO} da moeda ({moeda}) frente ao USD (+ = valorizou vs USD)", ANO_ALVO_MACRO, "pos" if (fx_pct or 0) > 0 else ("neg" if (fx_pct or 0) < 0 else "")),
            "reservas_pib": _mk_cell(_fmt_br_num(res_pib, 1, False, "%"), res_pib, f"Reservas Internacionais / PIB ({ano_rp or ''}) — Banco Mundial / FMI", ano_rp),
            "reservas_imp": _mk_cell(_fmt_br_num(res_mo, 1, False, " m"), res_mo, f"Reservas em meses de importação ({ano_rmo or ''}) — Banco Mundial", ano_rmo),
            "reservas_cp": _mk_cell(_fmt_br_num(res_cp, 2, False, "x"), res_cp, f"Cobertura Reservas / Dívida Externa de Curto Prazo ({ano_rcp or ''}) — Banco Mundial", ano_rcp),
            "rating": _mk_cell(rt_txt, rt_score, f"Rating Soberano (S&P / Moody's / Fitch) — Ordenação por qualidade creditícia ({rt_txt})", ANO_ALVO_MACRO if reg_rt else None),
            "cds_5y": _mk_cell(
                (_fmt_br_num(cds_val, 0, False, " bps") + ("*" if cds_proxy else "")) if cds_val else "—",
                cds_val,
                ("Default Spread Soberano (NYU/Damodaran)* em bps" if cds_proxy else "CDS Soberano 5 anos em bps (Mercado)") if cds_val else "Sem CDS líquido ou spread soberano aberto",
                ANO_ALVO_MACRO if cds_val else None,
            ),
        }
        celulas["cambio_ytd"]["fixa"] = fx_fixa
        linhas.append({"iso3": iso3, "nome_pt": nome_pt, "moeda": moeda, "regiao": regiao, "grupos": sorted(grupos), "celulas": celulas})

    usd_brl_spot = None
    try:
        r_fx = _get_http_session().get("https://open.er-api.com/v6/latest/USD", timeout=10)
        if r_fx.status_code == 200:
            usd_brl_spot = _parse_num_m(((r_fx.json() or {}).get("rates") or {}).get("BRL"))
    except Exception:
        pass
    if not usd_brl_spot:
        try:
            r_yf_b = _get_http_session().get("https://query1.finance.yahoo.com/v8/finance/chart/USDBRL=X?range=5d&interval=1d", timeout=8, headers=HEADERS)
            if r_yf_b.status_code == 200:
                closes_b = (((((r_yf_b.json() or {}).get("chart") or {}).get("result") or [{}])[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
                vals_b = [float(x) for x in closes_b if x is not None and float(x) > 0]
                if vals_b:
                    usd_brl_spot = vals_b[-1]
        except Exception:
            pass
    brl_ytd_val = (fx_map.get("BRL") or (0.0, False))[0]

    pacote = {
        "atualizado_em": datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC"),
        "ano_alvo": ANO_ALVO_MACRO,
        "usd_brl": usd_brl_spot or 5.75,
        "brl_ytd": brl_ytd_val,
        "linhas": linhas,
        "resumo_fontes": {
            "fmi_pib": max(len(res_map.get("imf_gdp") or {}), len(res_map.get("imf_nom") or {})),
            "juros_bc": len(juros_map),
            "ratings": len(ratings_map),
            "cds_5y": len(cds_map),
            "moedas_fx": len(fx_map),
        },
    }
    with _CACHE_LOCK:
        _CACHE_MEM["ts"] = time.monotonic()
        _CACHE_MEM["dados"] = pacote
    _salvar_cache_disco_macro(pacote)
    return pacote


def _extrair_json_ia(txt: str):
    if not txt:
        return None
    s = txt.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", s, flags=re.I)
    if m:
        s = m.group(1).strip()
    elif s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I).strip()
    m2 = re.search(r"(\[[\s\S]*\]|\{[\s\S]*\})", s)
    if m2:
        try:
            return json.loads(m2.group(1))
        except Exception:
            pass
    try:
        return json.loads(s)
    except Exception:
        pass

    # Recuperação incremental: extrai objetos JSON completos mesmo se a resposta foi truncada no final
    dec = json.JSONDecoder()
    objs: list[dict] = []
    idx = 0
    n_s = len(s)
    while idx < n_s:
        pos = s.find("{", idx)
        if pos == -1:
            break
        try:
            obj, end_pos = dec.raw_decode(s, pos)
            if isinstance(obj, dict):
                objs.append(obj)
            idx = max(pos + 1, end_pos)
        except Exception:
            idx = pos + 1
    return objs if objs else None


def _normalizar_lista_registros_ia(parsed) -> list[dict]:
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    if isinstance(parsed, dict):
        for k_wrap in ("paises", "countries", "data", "dados", "results", "itens"):
            val_w = parsed.get(k_wrap)
            if isinstance(val_w, list):
                return [x for x in val_w if isinstance(x, dict)]
        # Dict indexado por ISO3 ou nome de país: {"BRA": {...}, "USA": {...}}
        out_map: list[dict] = []
        eh_mapa_paises = any(isinstance(v, dict) for v in parsed.values())
        if eh_mapa_paises and not any(k in parsed for k in ("iso3", "pais", "country", "juros_aa_pct", "inflacao_pct")):
            for k_p, v_p in parsed.items():
                if isinstance(v_p, dict):
                    out_map.append({"iso3": k_p, **v_p})
            if out_map:
                return out_map
        return [parsed]
    return []


COLUNAS_IA_EDITAVEIS = (
    "pib_total", "pib_pc", "regime", "pib_2026", "desemprego", "informalidade",
    "inflacao", "juros", "juro_real", "primario", "desp_juros", "nominal", "divida_pib",
    "dif_rg", "div_int_ext", "div_moeda_estr", "prazo_venc", "conta_corrente",
    "cambio_ytd", "reservas_pib", "reservas_imp", "reservas_cp", "rating", "cds_5y",
)

_SCHEMA_CAMPOS_IA: dict[str, tuple[tuple[str, ...], str]] = {
    "pib_total": (("pib_total_bi_usd",), "pib_total_bi_usd (float, PIB nominal em bilhões US$)"),
    "pib_pc": (("pib_pc_usd",), "pib_pc_usd (float, PIB per capita em US$)"),
    "regime": (("regime",), "regime (str curta, ex: Flutuante / Metas de Inflação, Câmbio Fixo, Dolarizado)"),
    "pib_2026": (("pib_cresc_pct",), "pib_cresc_pct (float, crescimento real anual do PIB em %)"),
    "desemprego": (("desemprego_pct",), "desemprego_pct (float, taxa de desemprego em %)"),
    "informalidade": (("informalidade_pct",), "informalidade_pct (float, emprego informal em %)"),
    "inflacao": (("inflacao_pct",), "inflacao_pct (float, CPI anual %)"),
    "juros": (("juros_aa_pct",), "juros_aa_pct (float, taxa básica do Banco Central % a.a.)"),
    "primario": (("primario_pib_pct",), "primario_pib_pct (float, resultado fiscal primário % PIB)"),
    "desp_juros": (("desp_juros_pib_pct",), "desp_juros_pib_pct (float, despesa com juros % PIB)"),
    "nominal": (("nominal_pib_pct",), "nominal_pib_pct (float, resultado fiscal nominal % PIB)"),
    "divida_pib": (("divida_pib_pct",), "divida_pib_pct (float, dívida bruta do governo geral % PIB)"),
    "div_int_ext": (("div_int_pct", "div_ext_pct"), "div_int_pct (float, % dívida interna), div_ext_pct (float, % dívida externa)"),
    "div_moeda_estr": (("div_moeda_estr_pct",), "div_moeda_estr_pct (float, % da dívida em moeda estrangeira)"),
    "prazo_venc": (("prazo_medio_anos", "venc_12m_pct"), "prazo_medio_anos (float, anos), venc_12m_pct (float, % vencendo em 12m)"),
    "conta_corrente": (("conta_corrente_pct",), "conta_corrente_pct (float, saldo em conta corrente % PIB)"),
    "cambio_ytd": (("cambio_ytd_pct",), f"cambio_ytd_pct (float, variação YTD {ANO_ALVO_MACRO} da moeda vs USD, + = valorizou)"),
    "reservas_pib": (("reservas_pib_pct",), "reservas_pib_pct (float, reservas internacionais % PIB)"),
    "reservas_imp": (("reservas_meses_imp",), "reservas_meses_imp (float, reservas em meses de importação)"),
    "reservas_cp": (("reservas_cp_x",), "reservas_cp_x (float, razão reservas / dívida externa de curto prazo)"),
    "rating": (("rating_sp", "rating_moodys", "rating_fitch"), "rating_sp (str), rating_moodys (str), rating_fitch (str)"),
    "cds_5y": (("cds_5y_bps",), "cds_5y_bps (float, CDS soberano 5 anos em bps)"),
}



def _aplicar_registros_ia_pacote(
    pacote: dict,
    regs: list[dict],
    mapa_linhas: dict[str, dict],
    somente_vazios: bool,
    cols_set: set[str] | None,
    stats: dict,
    fonte_padrao: str = "Gemini Web Search",
):
    for reg in regs:
        if not isinstance(reg, dict):
            continue
        iso3 = str(reg.get("iso3") or reg.get("iso") or "").strip().upper()
        if iso3 not in mapa_linhas:
            nome_cand = str(reg.get("pais") or reg.get("country") or reg.get("nome") or reg.get("iso3") or "").strip()
            iso_res = resolver_iso3_pais(nome_cand)
            if iso_res and iso_res in mapa_linhas:
                iso3 = iso_res
        it = mapa_linhas.get(iso3)
        if not it:
            continue
        stats["paises_proc"] += 1
        stats["tokens_in"] += int(reg.get("_tokens_in") or 0)
        stats["tokens_out"] += int(reg.get("_tokens_out") or 0)
        cels = it["celulas"]
        ano_r = int(_parse_num_m(reg.get("ano_ref")) or ANO_ALVO_MACRO)
        fonte_r = str(reg.get("fonte") or fonte_padrao)

        def _pode(k_c: str) -> bool:
            if cols_set is not None and k_c not in cols_set:
                return False
            if not somente_vazios:
                return True
            cur = cels.get(k_c) or {}
            return cur.get("txt") == "—" or bool(cur.get("fora_ano"))

        def _set(k_c: str, txt: str, sort_v, desc_base: str, cls: str = "", html_txt: str | None = None):
            cels[k_c] = _mk_cell(txt, sort_v, f"{desc_base} · 🤖 IA ({fonte_r}, {ano_r})", ano_r, cls, html_txt)
            stats["celulas_att"] += 1

        def _g(*chaves: str):
            for ch in chaves:
                if ch in reg and reg.get(ch) is not None:
                    return reg.get(ch)
            return None

        v_pib_bi = _parse_num_m(_g("pib_total_bi_usd", "pib_total"))
        if v_pib_bi is not None and v_pib_bi > 0 and _pode("pib_total"):
            _set("pib_total", _fmt_usd_compacto(v_pib_bi * 1e9), v_pib_bi * 1e9, "PIB Nominal")
        v_pc = _parse_num_m(_g("pib_pc_usd", "pib_pc"))
        if v_pc is not None and v_pc > 0 and _pode("pib_pc"):
            _set("pib_pc", f"${v_pc:,.0f}".replace(",", "."), v_pc, "PIB per Capita")
        v_reg_s = _g("regime")
        if v_reg_s and str(v_reg_s).strip().lower() not in {"null", "none", "n/a", "—", "-"} and _pode("regime"):
            reg_str = str(v_reg_s).strip()
            _set("regime", reg_str, reg_str, "Regime Cambial / Monetário")
        v_g = _parse_num_m(_g("pib_cresc_pct", "pib_2026"))
        if v_g is not None and _pode("pib_2026"):
            _set("pib_2026", _fmt_br_num(v_g, 1, True, "%"), v_g, "Crescimento Real PIB", "pos" if v_g > 0 else ("neg" if v_g < 0 else ""))
        v_des = _parse_num_m(_g("desemprego_pct", "desemprego"))
        if v_des is not None and _pode("desemprego"):
            _set("desemprego", _fmt_br_num(v_des, 1, False, "%"), v_des, "Desemprego")
        v_inf_t = _parse_num_m(_g("informalidade_pct", "informalidade"))
        if v_inf_t is not None and _pode("informalidade"):
            _set("informalidade", _fmt_br_num(v_inf_t, 1, False, "%"), v_inf_t, "Informalidade")
        v_cpi = _parse_num_m(_g("inflacao_pct", "inflacao"))
        if v_cpi is not None and _pode("inflacao"):
            _set("inflacao", _fmt_br_num(v_cpi, 1, False, "%"), v_cpi, "Inflação CPI")
        v_jur = _parse_num_m(_g("juros_aa_pct", "juros"))
        if v_jur is not None and _pode("juros"):
            _set("juros", _fmt_br_num(v_jur, 2, False, "%"), v_jur, "Juros BC")
        v_prim = _parse_num_m(_g("primario_pib_pct", "primario"))
        if v_prim is not None and _pode("primario"):
            _set("primario", _fmt_br_num(v_prim, 2, True, "%"), v_prim, "Primário % PIB", "pos" if v_prim > 0 else ("neg" if v_prim < 0 else ""))
        v_nom = _parse_num_m(_g("nominal_pib_pct", "nominal"))
        if v_nom is not None and _pode("nominal"):
            _set("nominal", _fmt_br_num(v_nom, 1, True, "%"), v_nom, "Nominal % PIB", "pos" if v_nom > 0 else ("neg" if v_nom < 0 else ""))
        v_dj = _parse_num_m(_g("desp_juros_pib_pct", "desp_juros"))
        if v_dj is None and v_prim is not None and v_nom is not None:
            v_dj = v_prim - v_nom
        if v_dj is not None and _pode("desp_juros"):
            _set("desp_juros", _fmt_br_num(v_dj, 2, False, "%"), v_dj, "Despesa c/ Juros % PIB")
        v_div = _parse_num_m(_g("divida_pib_pct", "divida_pib"))
        if v_div is not None and _pode("divida_pib"):
            _set("divida_pib", _fmt_br_num(v_div, 1, False, "%"), v_div, "Dívida/PIB")
        v_di = _parse_num_m(_g("div_int_pct"))
        v_de = _parse_num_m(_g("div_ext_pct"))
        if v_di is not None and v_de is not None and _pode("div_int_ext"):
            _set("div_int_ext", f"{_fmt_br_num(v_di, 1, suf='%')} / {_fmt_br_num(v_de, 1, suf='%')}", v_de, "Dívida Int. / Ext.", html_txt=f"{_fmt_br_num(v_di, 1, suf='%')} /<br>{_fmt_br_num(v_de, 1, suf='%')}")
        v_fx_d = _parse_num_m(_g("div_moeda_estr_pct", "div_moeda_estr"))
        if v_fx_d is not None and _pode("div_moeda_estr"):
            _set("div_moeda_estr", _fmt_br_num(v_fx_d, 1, False, "%"), v_fx_d, "Dívida Moeda Estrangeira")
        v_pm = _parse_num_m(_g("prazo_medio_anos"))
        v_v12 = _parse_num_m(_g("venc_12m_pct"))
        if (v_pm is not None or v_v12 is not None) and _pode("prazo_venc"):
            pv_t = f"{_fmt_br_num(v_pm, 1, suf=' a') if v_pm is not None else '—'} / {_fmt_br_num(v_v12, 1, suf='%') if v_v12 is not None else '—'}"
            pv_h = f"{_fmt_br_num(v_pm, 1, suf=' a') if v_pm is not None else '—'} /<br>{_fmt_br_num(v_v12, 1, suf='%') if v_v12 is not None else '—'}"
            _set("prazo_venc", pv_t, v_pm if v_pm is not None else v_v12, "Prazo Médio / Venc. 12m", html_txt=pv_h)
        v_ca = _parse_num_m(_g("conta_corrente_pct", "conta_corrente"))
        if v_ca is not None and _pode("conta_corrente"):
            _set("conta_corrente", _fmt_br_num(v_ca, 1, True, "%"), v_ca, "Conta Corrente % PIB", "pos" if v_ca > 0 else ("neg" if v_ca < 0 else ""))
        v_cy = _parse_num_m(_g("cambio_ytd_pct", "cambio_ytd"))
        if v_cy is not None and _pode("cambio_ytd"):
            _set("cambio_ytd", _fmt_br_num(v_cy, 1, True, "%"), v_cy, "Câmbio YTD vs USD", "pos" if v_cy > 0 else ("neg" if v_cy < 0 else ""))
            cels["cambio_ytd"]["fixa"] = False
        v_rp = _parse_num_m(_g("reservas_pib_pct", "reservas_pib"))
        if v_rp is not None and _pode("reservas_pib"):
            _set("reservas_pib", _fmt_br_num(v_rp, 1, False, "%"), v_rp, "Reservas/PIB")
        v_rm = _parse_num_m(_g("reservas_meses_imp", "reservas_imp"))
        if v_rm is not None and _pode("reservas_imp"):
            _set("reservas_imp", _fmt_br_num(v_rm, 1, False, " m"), v_rm, "Reservas Meses Importação")
        v_rc = _parse_num_m(_g("reservas_cp_x", "reservas_cp"))
        if v_rc is not None and _pode("reservas_cp"):
            _set("reservas_cp", _fmt_br_num(v_rc, 2, False, "x"), v_rc, "Reservas / Dív. Ext. Curto Prazo")
        rt_d = {"sp": reg.get("rating_sp"), "moodys": reg.get("rating_moodys"), "fitch": reg.get("rating_fitch")}
        if not any(rt_d.values()) and isinstance(reg.get("rating"), str) and "/" in reg.get("rating", ""):
            partes_rt = [p.strip() for p in reg["rating"].split("/")]
            if len(partes_rt) >= 1:
                rt_d["sp"] = partes_rt[0]
            if len(partes_rt) >= 2:
                rt_d["moodys"] = partes_rt[1]
            if len(partes_rt) >= 3:
                rt_d["fitch"] = partes_rt[2]
        rt_d = {k: str(v).strip() for k, v in rt_d.items() if v and str(v).strip().lower() not in {"null", "none", "n/a", "—", "-"}}
        if rt_d and _pode("rating"):
            rt_s = " / ".join([rt_d.get("sp") or "—", rt_d.get("moodys") or "—", rt_d.get("fitch") or "—"])
            _set("rating", rt_s, _score_rating_soberano(rt_d), f"Rating Soberano ({rt_s})")
        v_cds = _parse_num_m(_g("cds_5y_bps", "cds_5y"))
        if v_cds is not None and v_cds > 0 and _pode("cds_5y"):
            _set("cds_5y", _fmt_br_num(v_cds, 0, False, " bps"), v_cds, "CDS 5Y")

        # Recalcular Juro Real (Fisher) e Diferencial r - g
        j_u = _parse_num_m((cels.get("juros") or {}).get("sort"))
        i_u = _parse_num_m((cels.get("inflacao") or {}).get("sort"))
        g_u = _parse_num_m((cels.get("pib_2026") or {}).get("sort"))
        d_u = _parse_num_m((cels.get("divida_pib") or {}).get("sort"))
        dj_u = _parse_num_m((cels.get("desp_juros") or {}).get("sort"))
        jr_u = None
        if j_u is not None and i_u is not None and (1.0 + i_u / 100.0) > 0.05 and (
            cols_set is None or "juro_real" in cols_set or "juros" in cols_set or "inflacao" in cols_set
        ):
            jr_u = (((1.0 + j_u / 100.0) / (1.0 + i_u / 100.0)) - 1.0) * 100.0
            _set("juro_real", _fmt_br_num(jr_u, 2, True, "%"), jr_u, "Fisher: (1+Juro)/(1+Infl)−1", "pos" if jr_u > 0 else ("neg" if jr_u < 0 else ""))
        elif (cels.get("juro_real") or {}).get("sort") is not None:
            jr_u = _parse_num_m((cels.get("juro_real") or {}).get("sort"))
        if g_u is not None and (
            cols_set is None or bool(cols_set & {"dif_rg", "desp_juros", "divida_pib", "inflacao", "pib_2026", "juros"})
        ):
            rr_u = None
            if dj_u is not None and d_u is not None and d_u > 1.0 and i_u is not None and (1.0 + i_u / 100.0) > 0.05:
                rn = (dj_u / d_u) * 100.0
                rr_u = (((1.0 + rn / 100.0) / (1.0 + i_u / 100.0)) - 1.0) * 100.0
            elif jr_u is not None:
                rr_u = jr_u
            if rr_u is not None:
                rg_u = rr_u - g_u
                _set("dif_rg", _fmt_br_num(rg_u, 2, True, " p.p."), rg_u, f"r − g ({rr_u:.2f}% − {g_u:.2f}%)", "neg" if rg_u > 0 else ("pos" if rg_u < 0 else ""))


def gerar_prompt_macro_ia(
    pacote: dict,
    isos_alvo: list[str],
    somente_vazios: bool = True,
    cols_alvo: list[str] | None = None,
) -> tuple[str, dict]:
    """Gera um prompt pronto para colar no Google AI Studio (com Google Search) para os países e indicadores escolhidos."""
    linhas = pacote.get("linhas") or []
    mapa_linhas = {l["iso3"]: l for l in linhas if l.get("iso3")}
    lista_alvo = [mapa_linhas[i] for i in isos_alvo if i in mapa_linhas]
    cols_set = set(cols_alvo) if cols_alvo else set(_SCHEMA_CAMPOS_IA.keys())
    if "juro_real" in cols_set:
        cols_set |= {"juros", "inflacao"}
    if "dif_rg" in cols_set:
        cols_set |= {"desp_juros", "divida_pib", "inflacao", "pib_2026", "juros"}

    chaves_ativas = [k for k in _SCHEMA_CAMPOS_IA.keys() if k in cols_set]
    if not chaves_ativas:
        chaves_ativas = list(_SCHEMA_CAMPOS_IA.keys())

    itens_paises: list[str] = []
    campos_usados: set[str] = set()
    for it in lista_alvo:
        cels = it.get("celulas") or {}
        if cols_alvo is None and somente_vazios:
            falt = [
                k_c for k_c in chaves_ativas
                if (cels.get(k_c) or {}).get("txt") == "—" or bool((cels.get(k_c) or {}).get("fora_ano"))
            ]
            if not falt:
                falt = list(chaves_ativas)
            campos_usados.update(falt)
            ch_txt = ",".join(ch for k_c in falt for ch in _SCHEMA_CAMPOS_IA[k_c][0])
            itens_paises.append(f"- {it['iso3']} ({it['nome_pt']}, {it['moeda']}): campos=[{ch_txt}]")
        else:
            campos_usados.update(chaves_ativas)
            itens_paises.append(f"- {it['iso3']} ({it['nome_pt']}, {it['moeda']})")

    if not campos_usados:
        campos_usados = set(chaves_ativas)
    desc_campos = ["iso3 (str, código ISO-3)", "ano_ref (int, ano do dado)", "fonte (str curta, ex: FMI/BC/TradingEconomics)"]
    for k_c in _SCHEMA_CAMPOS_IA:
        if k_c in campos_usados:
            desc_campos.append(_SCHEMA_CAMPOS_IA[k_c][1])

    escopo_txt = (
        "TODOS os indicadores solicitados"
        if not (cols_alvo is None and somente_vazios)
        else "os campos indicados para cada país"
    )
    prompt = (
        f"Ative a pesquisa na web (Google Search) e busque os dados macroeconômicos e fiscais OFICIAIS mais recentes "
        f"({ANO_ALVO_MACRO} ou último dado oficial divulgado) para {escopo_txt} dos países listados abaixo.\n"
        "REGRAS DE FORMATO (OBRIGATÓRIO):\n"
        "1. Responda SOMENTE com um único bloco ```json contendo um array JSON válido e compacto (sem texto antes/depois e sem tabela Markdown).\n"
        "2. Use EXATAMENTE as chaves abaixo (em números use ponto decimal, sem '%' ou 'R$'; omita a chave se não houver dado confiável).\n"
        "Chaves aceitas:\n"
        + "\n".join(f"- {d}" for d in desc_campos)
        + "\n\nPaíses:\n"
        + "\n".join(itens_paises)
    )
    return prompt, {"qtd_paises": len(lista_alvo), "qtd_indicadores": len(campos_usados), "chars": len(prompt)}


def _filtrar_regs_para_override(
    regs: list[dict],
    mapa_linhas: dict[str, dict],
    cols_set: set[str] | None,
    fonte_padrao: str,
) -> list[dict]:
    chaves_permitidas = {"ano_ref", "fonte"}
    if cols_set is not None:
        for k_c in cols_set:
            if k_c in _SCHEMA_CAMPOS_IA:
                chaves_permitidas.update(_SCHEMA_CAMPOS_IA[k_c][0])
        if "rating" in cols_set:
            chaves_permitidas.add("rating")
    out: list[dict] = []
    for reg in regs:
        if not isinstance(reg, dict):
            continue
        iso3 = str(reg.get("iso3") or reg.get("iso") or "").strip().upper()
        if iso3 not in mapa_linhas:
            nome_cand = str(reg.get("pais") or reg.get("country") or reg.get("nome") or reg.get("iso3") or "").strip()
            iso_res = resolver_iso3_pais(nome_cand)
            if iso_res and iso_res in mapa_linhas:
                iso3 = iso_res
        if iso3 not in mapa_linhas:
            continue
        limpo = {"iso3": iso3}
        for k, v in reg.items():
            if k in ("_tokens_in", "_tokens_out", "iso3", "iso", "pais", "country", "nome"):
                continue
            if v is None:
                continue
            if cols_set is not None and k not in chaves_permitidas:
                continue
            limpo[k] = v
        if not limpo.get("fonte"):
            limpo["fonte"] = fonte_padrao
        if len(limpo) > 2:
            out.append(limpo)
    return out


def mesclar_overrides_macro(
    overrides_atuais: dict | None,
    regs_validos: list[dict],
    somente_vazios: bool,
) -> dict:
    """Mescla registros atualizados pela IA num dicionário compacto pronto para persistência."""
    base = dict(overrides_atuais) if isinstance(overrides_atuais, dict) else {}
    regs_map = dict(base.get("registros") or {})
    chave_modo = "fill" if somente_vazios else "force"
    for reg in regs_validos or []:
        if not isinstance(reg, dict):
            continue
        iso3 = str(reg.get("iso3") or "").strip().upper()
        if not iso3:
            continue
        atual_p = dict(regs_map.get(iso3) or {})
        bloco_m = dict(atual_p.get(chave_modo) or {})
        for k, v in reg.items():
            if k == "iso3" or v is None:
                continue
            bloco_m[k] = v
        atual_p[chave_modo] = bloco_m
        regs_map[iso3] = atual_p
    return {
        "v": 1,
        "atualizado_em": datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC"),
        "registros": regs_map,
    }


def aplicar_overrides_macro_ia(pacote: dict, overrides: dict | None) -> tuple[dict, int]:
    """Reaplica os overrides salvos da IA sobre o pacote do Macro Global e atualiza cache em memória/disco."""
    if not isinstance(overrides, dict) or not isinstance(pacote, dict):
        return pacote, 0
    regs_map = overrides.get("registros") or {}
    if not isinstance(regs_map, dict) or not regs_map:
        return pacote, 0
    linhas = pacote.get("linhas") or []
    mapa_linhas = {l["iso3"]: l for l in linhas if l.get("iso3")}
    regs_fill: list[dict] = []
    regs_force: list[dict] = []
    for iso3, entry in regs_map.items():
        if not isinstance(entry, dict) or iso3 not in mapa_linhas:
            continue
        if isinstance(entry.get("fill"), dict) and entry["fill"]:
            regs_fill.append({"iso3": iso3, **entry["fill"]})
        if isinstance(entry.get("force"), dict) and entry["force"]:
            regs_force.append({"iso3": iso3, **entry["force"]})
    if not regs_fill and not regs_force:
        return pacote, 0

    stats = {"paises_proc": 0, "celulas_att": 0, "tokens_in": 0, "tokens_out": 0, "erros": []}
    if regs_fill:
        _aplicar_registros_ia_pacote(
            pacote, regs_fill, mapa_linhas, True, None, stats, fonte_padrao="Google AI Studio"
        )
    if regs_force:
        _aplicar_registros_ia_pacote(
            pacote, regs_force, mapa_linhas, False, None, stats, fonte_padrao="Google AI Studio"
        )
    if stats["celulas_att"] > 0:
        if overrides.get("atualizado_em"):
            pacote["atualizado_em"] = str(overrides["atualizado_em"])
        with _CACHE_LOCK:
            _CACHE_MEM["ts"] = time.monotonic()
            _CACHE_MEM["dados"] = pacote
        _salvar_cache_disco_macro(pacote)
    return pacote, int(stats["celulas_att"])


def aplicar_json_macro_ia(
    pacote: dict,
    texto_resposta: str,
    cols_alvo: list[str] | None = None,
    somente_vazios: bool = False,
) -> tuple[dict, dict]:
    """Aplica na tabela Macro Global o JSON retornado pelo Google AI Studio e salva no cache."""
    stats = {"paises_proc": 0, "celulas_att": 0, "tokens_in": 0, "tokens_out": 0, "erros": [], "regs_validos": []}
    regs = _normalizar_lista_registros_ia(_extrair_json_ia(texto_resposta))
    if not regs:
        stats["erros"].append("Não foi possível encontrar um JSON válido na resposta colada. Cole o bloco ```json [...] ``` retornado pelo Google AI Studio.")
        return pacote, stats
    linhas = pacote.get("linhas") or []
    mapa_linhas = {l["iso3"]: l for l in linhas if l.get("iso3")}
    cols_set = set(cols_alvo) if cols_alvo else None
    _aplicar_registros_ia_pacote(
        pacote, regs, mapa_linhas, somente_vazios, cols_set, stats, fonte_padrao="Google AI Studio"
    )
    if stats["celulas_att"] == 0 and not stats["erros"]:
        stats["erros"].append("O JSON foi lido, mas nenhum país/campo compatível foi atualizado. Verifique os códigos ISO3 e nomes das chaves.")
        return pacote, stats

    stats["regs_validos"] = _filtrar_regs_para_override(regs, mapa_linhas, cols_set, "Google AI Studio")
    pacote["atualizado_em"] = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    with _CACHE_LOCK:
        _CACHE_MEM["ts"] = time.monotonic()
        _CACHE_MEM["dados"] = pacote
    _salvar_cache_disco_macro(pacote)
    return pacote, stats



# ----------------------------------------------------------------------
# GRÁFICOS VISUAIS: RANKING FISCAL & HISTÓRICO PRIMÁRIO VS JUROS
# ----------------------------------------------------------------------

# Séries anuais históricas consolidadas (FMI WEO / Banco Mundial / BCs)
_HIST_PRIMARIO_REF: dict[str, dict[int, float]] = {
    "USA": {
        1995: 1.1, 1996: 1.5, 1997: 2.1, 1998: 2.9, 1999: 3.2, 2000: 4.1, 2001: 2.0,
        2002: -1.7, 2003: -2.7, 2004: -2.3, 2005: -1.6, 2006: -0.6, 2007: -1.1,
        2008: -4.8, 2009: -10.9, 2010: -9.5, 2011: -8.5, 2012: -6.9, 2013: -3.8,
        2014: -3.1, 2015: -2.6, 2016: -3.3, 2017: -3.5, 2018: -4.4, 2019: -4.7,
        2020: -13.3, 2021: -10.1, 2022: -3.7, 2023: -4.9, 2024: -4.6, 2025: -3.9, 2026: -3.8,
    },
    "CHN": {
        1995: -1.4, 1996: -1.3, 1997: -1.2, 1998: -1.8, 1999: -1.64, 2000: -2.1, 2001: -2.0,
        2002: -2.2, 2003: -1.8, 2004: -0.8, 2005: -0.7, 2006: -0.2, 2007: 0.9, 2008: 0.5,
        2009: -1.8, 2010: -0.4, 2011: 0.4, 2012: 0.2, 2013: -0.4, 2014: -0.5, 2015: -2.3,
        2016: -3.1, 2017: -3.3, 2018: -4.1, 2019: -5.4, 2020: -9.7, 2021: -5.2,
        2022: -7.5, 2023: -6.8, 2024: -7.1, 2025: -6.9, 2026: -6.8,
    },
    "BRA": {
        1995: 0.38, 1996: -0.09, 1997: -0.93, 1998: 0.01, 1999: 3.14, 2000: 3.47, 2001: 3.54,
        2002: 3.77, 2003: 4.14, 2004: 4.49, 2005: 4.71, 2006: 3.79, 2007: 3.86, 2008: 3.32,
        2009: 1.95, 2010: 2.62, 2011: 2.97, 2012: 2.22, 2013: 1.72, 2014: -0.57,
        2015: -1.88, 2016: -2.48, 2017: -1.69, 2018: -1.57, 2019: -0.85, 2020: -9.24,
        2021: 0.73, 2022: 1.25, 2023: -2.28, 2024: -0.40, 2025: 0.10, 2026: 0.20,
    },
    "DEU": {
        1995: 0.2, 1998: 1.1, 2000: 4.2, 2003: -0.7, 2007: 2.8, 2009: -0.5,
        2011: 1.9, 2014: 2.2, 2017: 2.4, 2019: 2.2, 2020: -3.7, 2022: -1.7, 2024: -1.9, 2025: -2.1, 2026: -1.8,
    },
    "JPN": {
        1995: -2.9, 1999: -5.7, 2003: -4.9, 2007: -1.9, 2009: -7.5, 2013: -6.2,
        2016: -3.1, 2019: -2.4, 2020: -8.1, 2022: -4.9, 2024: -1.8, 2025: -0.5, 2026: -0.4,
    },
}

_HIST_JUROS_REF: dict[str, dict[int, float]] = {
    "USA": {
        1995: 5.5, 1996: 5.25, 1997: 5.5, 1998: 4.75, 1999: 5.5, 2000: 6.5, 2001: 1.75,
        2002: 1.25, 2003: 1.0, 2004: 2.25, 2005: 4.25, 2006: 5.25, 2007: 4.25,
        2008: 0.25, 2009: 0.25, 2010: 0.25, 2011: 0.25, 2012: 0.25, 2013: 0.25,
        2014: 0.25, 2015: 0.5, 2016: 0.75, 2017: 1.5, 2018: 2.5, 2019: 1.75,
        2020: 0.25, 2021: 0.25, 2022: 4.5, 2023: 5.5, 2024: 4.5, 2025: 3.75, 2026: 3.5,
    },
    "CHN": {
        1995: 10.98, 1996: 7.47, 1997: 5.67, 1998: 3.78, 1999: 5.85, 2000: 5.85, 2001: 5.85,
        2002: 5.31, 2003: 5.31, 2004: 5.58, 2005: 5.58, 2006: 6.12, 2007: 7.47,
        2008: 5.31, 2009: 5.31, 2010: 5.81, 2011: 6.56, 2012: 6.0, 2013: 6.0,
        2014: 5.6, 2015: 4.35, 2016: 4.35, 2017: 4.35, 2018: 4.35, 2019: 4.15,
        2020: 3.85, 2021: 3.8, 2022: 3.65, 2023: 3.45, 2024: 3.1, 2025: 3.0, 2026: 2.9,
    },
    "BRA": {
        1995: 42.0, 1996: 27.0, 1997: 38.0, 1998: 29.0, 1999: 19.0, 2000: 15.75, 2001: 19.0,
        2002: 25.0, 2003: 16.5, 2004: 17.75, 2005: 18.0, 2006: 13.25, 2007: 11.25,
        2008: 13.75, 2009: 8.75, 2010: 10.75, 2011: 11.0, 2012: 7.25, 2013: 10.0,
        2014: 11.75, 2015: 14.25, 2016: 13.75, 2017: 7.0, 2018: 6.5, 2019: 4.5,
        2020: 2.0, 2021: 9.25, 2022: 13.75, 2023: 11.75, 2024: 12.25, 2025: 14.25, 2026: 14.0,
    },
    "DEU": {
        1995: 4.5, 1999: 3.0, 2000: 4.75, 2003: 2.0, 2007: 4.0, 2009: 1.0,
        2011: 1.0, 2014: 0.05, 2016: 0.0, 2020: 0.0, 2022: 2.5, 2023: 4.5, 2024: 3.0, 2025: 2.5, 2026: 2.25,
    },
    "JPN": {
        1995: 0.5, 1999: 0.0, 2001: 0.0, 2006: 0.25, 2007: 0.5, 2008: 0.1,
        2016: -0.1, 2020: -0.1, 2023: -0.1, 2024: 0.25, 2025: 0.5, 2026: 0.75,
    },
}


_HIST_JUROS_ONLINE: dict[str, dict[int, float]] = {}
_HIST_META_ONLINE: dict[str, dict[str, str]] = {}


def obter_meta_historico_pais(iso3: str) -> dict[str, str]:
    iso_up = str(iso3 or "").strip().upper()
    with _HIST_IMF_LOCK:
        meta = dict(_HIST_META_ONLINE.get(iso_up) or {})
    if not meta and "_CACHE_MEM" in globals() and isinstance(_CACHE_MEM.get("dados"), dict):
        meta = dict((_CACHE_MEM["dados"].get("hist_meta_online") or {}).get(iso_up) or {})
    return meta


def _fetch_imf_hist_serie_pais(codigo: str, iso_up: str, sess: requests.Session) -> dict[int, float]:
    imf_hdrs = {**_WEB_HEADERS, "Accept": "application/json, text/plain, */*"}
    try:
        r = sess.get(f"https://www.imf.org/external/datamapper/api/v1/{codigo}/{iso_up}", headers=imf_hdrs, timeout=11)
        if r.status_code == 200:
            vals = ((r.json() or {}).get("values") or {}).get(codigo, {}).get(iso_up) or {}
            out = {}
            for k_y, v_y in vals.items():
                try:
                    ay = int(str(k_y)[:4])
                    fv = _parse_num_m(v_y)
                    if fv is not None and 1995 <= ay <= ANO_ALVO_MACRO:
                        out[ay] = fv
                except Exception:
                    pass
            if out:
                return out
    except Exception:
        pass

    # Fallback espelho DBnomics IMF/WEO
    for ds_code in ("WEO", "WEO_2026_04", "WEO_2025_10", "WEO_2024_10"):
        try:
            u_db = (
                f"https://api.db.nomics.world/v22/series/IMF/{ds_code}"
                f"?dimensions=%7B%22weo-country%22%3A%5B%22{iso_up}%22%5D%2C%22weo-subject%22%3A%5B%22{codigo}%22%5D%7D"
                f"&observations=1&limit=20"
            )
            r_db = sess.get(u_db, timeout=11, headers={"Accept": "application/json"})
            if r_db.status_code != 200:
                continue
            docs = ((r_db.json() or {}).get("series") or {}).get("docs") or []
            out_db: dict[int, float] = {}
            for doc in docs:
                for p_s, v_s in zip(doc.get("period") or [], doc.get("value") or []):
                    try:
                        ay = int(str(p_s)[:4])
                        fv = _parse_num_m(v_s)
                        if fv is not None and 1995 <= ay <= ANO_ALVO_MACRO:
                            out_db[ay] = fv
                    except Exception:
                        pass
            if out_db:
                return out_db
        except Exception:
            continue
    return {}


def _fetch_wb_hist_serie_pais(codigo: str, iso_up: str, sess: requests.Session) -> dict[int, float]:
    try:
        url_wb = f"https://api.worldbank.org/v2/country/{iso_up}/indicator/{codigo}?format=json&date=1995:{ANO_ALVO_MACRO}&per_page=100"
        r_wb = sess.get(url_wb, timeout=11, headers={"Accept": "application/json"})
        if r_wb.status_code == 200:
            js = r_wb.json()
            if isinstance(js, list) and len(js) > 1 and isinstance(js[1], list):
                out_wb: dict[int, float] = {}
                for row in js[1]:
                    try:
                        ay = int(str(row.get("date") or "0")[:4])
                        fv = _parse_num_m(row.get("value"))
                        if fv is not None and 1995 <= ay <= ANO_ALVO_MACRO:
                            out_wb[ay] = fv
                    except Exception:
                        pass
                return out_wb
    except Exception:
        pass
    return {}


def _fetch_bis_hist_juros_pais(iso_up: str, sess: requests.Session) -> dict[int, float]:
    if iso_up in EUROZONA_ISO3:
        iso2_bis = "XM"
    elif iso_up in USD_DOLLARIZED_ISO3:
        iso2_bis = "US"
    else:
        iso2_bis = (PAISES_BASE.get(iso_up) or ("", ""))[0]
    if not iso2_bis:
        return {}
    try:
        u_bis = f"https://stats.bis.org/api/v1/data/WS_CBPOL/M.{iso2_bis}?startPeriod=1995-01&detail=dataonly&format=csv"
        r_bis = sess.get(u_bis, timeout=11, headers=HEADERS)
        if r_bis.status_code == 200 and "OBS_VALUE" in r_bis.text:
            df_b = pd.read_csv(pd.io.common.StringIO(r_bis.text))
            col_per = "TIME_PERIOD" if "TIME_PERIOD" in df_b.columns else None
            if col_per and "OBS_VALUE" in df_b.columns:
                out_b: dict[int, tuple[str, float]] = {}
                for _, row in df_b.iterrows():
                    p_str = str(row.get(col_per) or "").strip()
                    fv = _parse_num_m(row.get("OBS_VALUE"))
                    if fv is None or len(p_str) < 4:
                        continue
                    try:
                        ay = int(p_str[:4])
                    except Exception:
                        continue
                    if 1995 <= ay <= ANO_ALVO_MACRO:
                        prev = out_b.get(ay)
                        if prev is None or p_str >= prev[0]:
                            out_b[ay] = (p_str, fv)
                return {ay: val for ay, (_, val) in out_b.items()}
    except Exception:
        pass
    return {}


def buscar_historico_pais_online(iso3: str) -> dict[int, float]:
    """Busca em paralelo séries históricas fiscais (FMI/DBnomics/Banco Mundial) e de juros (BIS/Banco Mundial)."""
    iso_up = str(iso3 or "").strip().upper()
    sess = _get_http_session()

    def _job_fiscal() -> tuple[dict[int, float], str]:
        d1 = _fetch_imf_hist_serie_pais("GGXONLB_NGDP", iso_up, sess)
        if d1:
            return d1, "Primário (% PIB · FMI WEO)"
        d2 = _fetch_wb_hist_serie_pais("GC.BAL.CASH.GD.ZS", iso_up, sess)
        if d2:
            return d2, "Saldo Fiscal Caixa (% PIB · Banco Mundial)"
        d3 = _fetch_imf_hist_serie_pais("GGXCNL_NGDP", iso_up, sess)
        if d3:
            return d3, "Resultado Fiscal Global (% PIB · FMI WEO)"
        return {}, ""

    def _job_juros() -> tuple[dict[int, float], str]:
        j1 = _fetch_bis_hist_juros_pais(iso_up, sess)
        if j1:
            return j1, "Taxa Básica BC (% a.a. · BIS)"
        j2 = _fetch_wb_hist_serie_pais("FR.INR.DPST", iso_up, sess)
        if j2:
            return j2, "Taxa Depósito/Ref. (% a.a. · Banco Mundial/IFS)"
        j3 = _fetch_wb_hist_serie_pais("FR.INR.LEND", iso_up, sess)
        if j3:
            return j3, "Taxa Empréstimo/Ref. (% a.a. · Banco Mundial/IFS)"
        return {}, ""

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_f = pool.submit(_job_fiscal)
        fut_j = pool.submit(_job_juros)
        out_fisc, f_src = fut_f.result()
        out_jur, j_src = fut_j.result()

    # Completa o ano corrente com os dados já carregados na tabela macro caso falte na série histórica
    if "_CACHE_MEM" in globals() and isinstance(_CACHE_MEM.get("dados"), dict):
        for it in (_CACHE_MEM["dados"].get("linhas") or []):
            if str(it.get("iso3") or "").upper() == iso_up:
                cels = it.get("celulas") or {}
                sv_p = (cels.get("primario") or {}).get("sort")
                if out_fisc and ANO_ALVO_MACRO not in out_fisc and isinstance(sv_p, (int, float)):
                    out_fisc[ANO_ALVO_MACRO] = float(sv_p)
                sv_j = (cels.get("juros") or {}).get("sort")
                if isinstance(sv_j, (int, float)) and ANO_ALVO_MACRO not in out_jur:
                    out_jur[ANO_ALVO_MACRO] = float(sv_j)
                    if not j_src:
                        j_src = "Taxa Atual BC"
                break

    with _HIST_IMF_LOCK:
        if out_fisc:
            _HIST_SERIES_IMF.setdefault("GGXONLB_NGDP", {})[iso_up] = out_fisc
        if out_jur:
            _HIST_JUROS_ONLINE[iso_up] = out_jur
        _HIST_META_ONLINE[iso_up] = {"prim_fonte": f_src, "jur_fonte": j_src}
        if "_CACHE_MEM" in globals() and isinstance(_CACHE_MEM.get("dados"), dict):
            if out_fisc:
                _CACHE_MEM["dados"].setdefault("imf_hist_prim", {})[iso_up] = out_fisc
            if out_jur:
                _CACHE_MEM["dados"].setdefault("hist_juros_online", {})[iso_up] = out_jur
            _CACHE_MEM["dados"].setdefault("hist_meta_online", {})[iso_up] = {"prim_fonte": f_src, "jur_fonte": j_src}

    return out_fisc if out_fisc else out_jur


def obter_serie_historica_pais(iso3: str) -> tuple[list[int], list[float | None], list[float | None]]:
    """Retorna (anos, primario_ou_fiscal_pib, juros_bc) de 1995 até o ano atual para o país."""
    iso_up = str(iso3 or "").strip().upper()
    anos = list(range(1995, ANO_ALVO_MACRO + 1))

    prim_fmi = _HIST_SERIES_IMF.get("GGXONLB_NGDP", {}).get(iso_up, {})
    if not prim_fmi and "_CACHE_MEM" in globals() and isinstance(_CACHE_MEM.get("dados"), dict):
        prim_fmi = (_CACHE_MEM["dados"].get("imf_hist_prim") or {}).get(iso_up) or {}
    prim_ref = _HIST_PRIMARIO_REF.get(iso_up, {})

    jur_on = _HIST_JUROS_ONLINE.get(iso_up, {})
    if not jur_on and "_CACHE_MEM" in globals() and isinstance(_CACHE_MEM.get("dados"), dict):
        jur_on = (_CACHE_MEM["dados"].get("hist_juros_online") or {}).get(iso_up) or {}
    jur_ref = _HIST_JUROS_REF.get(iso_up, {})

    y_prim: list[float | None] = []
    y_jur: list[float | None] = []
    for yr in anos:
        vp = prim_fmi.get(yr) if yr in prim_fmi else prim_ref.get(yr)
        y_prim.append(round(float(vp), 2) if vp is not None else None)
        vj = jur_ref.get(yr) if yr in jur_ref else jur_on.get(yr)
        y_jur.append(round(float(vj), 2) if vj is not None else None)
    return anos, y_prim, y_jur


def criar_fig_historico_primario_juros(iso3: str, nome_pais: str = "") -> go.Figure:
    """Gráfico histórico: Resultado Fiscal (% PIB em barras) e Juros (linha azul contínua com marcadores)."""
    anos, y_prim, y_jur = obter_serie_historica_pais(iso3)
    meta = obter_meta_historico_pais(iso3)
    nome_exib = nome_pais or PAISES_BASE.get(iso3, (None, iso3))[1]
    tit_graf = f"{nome_exib}: déficit e juros ao longo do tempo"
    lbl_fisc = meta.get("prim_fonte") or "Primário (% PIB: vermelho = déficit, verde = superávit)"
    lbl_jur = meta.get("jur_fonte") or "Taxa básica de juros do Banco Central"

    cores_barras = [
        ("#ef4444" if (v is not None and v < 0) else "#22c55e")
        for v in y_prim
    ]

    fig = go.Figure()
    if any(v is not None for v in y_prim):
        fig.add_trace(
            go.Bar(
                x=anos,
                y=y_prim,
                name="Resultado Fiscal (% PIB)",
                marker_color=cores_barras,
                marker_line_width=0,
                hovertemplate="<b>%{x}</b><br>Fiscal: <b>%{y:+.2f}% do PIB</b><extra></extra>",
                yaxis="y1",
            )
        )
    if any(v is not None for v in y_jur):
        fig.add_trace(
            go.Scatter(
                x=anos,
                y=y_jur,
                mode="lines+markers",
                name="Juros (% a.a.)",
                line=dict(color="#0ea5e9", width=2.5),
                marker=dict(size=6.5, color="#0284c7", line=dict(color="#7dd3fc", width=1.4)),
                hovertemplate="<b>%{x}</b><br>Juros: <b>%{y:.2f}% a.a.</b><extra></extra>",
                yaxis="y2" if any(v is not None for v in y_prim) else "y1",
            )
        )

    tem_fisc = any(v is not None for v in y_prim)
    fig.update_layout(
        title=dict(
            text=f"<b>{tit_graf}</b><br><span style='font-size:11.5px;color:#94a3b8;'>Barras = {lbl_fisc} · Linha azul = {lbl_jur}</span>",
            x=0.01,
            y=0.96,
            font=dict(size=14.5, color="#f8fafc"),
        ),
        margin=dict(l=54, r=58, t=66, b=36),
        paper_bgcolor="rgba(5,12,28,0.88)",
        plot_bgcolor="rgba(8,16,36,0.85)",
        height=390,
        bargap=0.26,
        hovermode="x unified",
        separators=",.",
        xaxis=dict(
            tickmode="linear",
            dtick=5,
            showgrid=True,
            gridcolor="rgba(148,163,184,0.12)",
            griddash="dot",
            showline=True,
            linecolor="rgba(148,163,184,0.32)",
            color="#cbd5e1",
            tickfont=dict(size=11),
        ),
        yaxis=dict(
            title=dict(text="Fiscal (% PIB)" if tem_fisc else "Juros (% a.a.)", font=dict(color="#f87171" if tem_fisc else "#38bdf8", size=11.5)),
            showgrid=True,
            gridcolor="rgba(148,163,184,0.14)",
            griddash="dot",
            showline=True,
            linecolor="rgba(148,163,184,0.32)",
            zeroline=True,
            zerolinecolor="rgba(255,255,255,0.28)",
            zerolinewidth=1.2,
            ticksuffix="%",
            color="#cbd5e1",
            side="left",
        ),
        yaxis2=dict(
            title=dict(text="Juros (% a.a.)", font=dict(color="#38bdf8", size=11.5)),
            showgrid=False,
            showline=True,
            linecolor="rgba(148,163,184,0.32)",
            zeroline=False,
            ticksuffix="%",
            color="#93c5fd",
            overlaying="y",
            side="right",
        ),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(size=11, color="#e2e8f0"),
        ),
    )
    return fig


def criar_fig_ranking_deficits(
    itens_filtrados: list[dict],
    criterio: str = "Maior déficit primeiro",
    limite: int = 25,
    escopo_lbl: str = "",
) -> go.Figure:
    """Gráfico horizontal de barras: Ranking de Déficit/Superávit e Juros."""
    dados_p: list[dict] = []
    for it in itens_filtrados:
        iso3 = it["iso3"]
        nome_pt = it["nome_pt"]
        cels = it.get("celulas") or {}
        v_prim = (cels.get("primario") or {}).get("sort")
        v_jur = (cels.get("juros") or {}).get("sort")
        if v_prim is None or not isinstance(v_prim, (int, float)):
            continue
        v_jur_f = float(v_jur) if isinstance(v_jur, (int, float)) else None
        dados_p.append({
            "iso3": iso3,
            "nome": nome_pt,
            "primario": float(v_prim),
            "juros": v_jur_f,
        })

    if not dados_p:
        fig_vazia = go.Figure()
        fig_vazia.update_layout(
            paper_bgcolor="rgba(5,12,28,0.88)",
            plot_bgcolor="rgba(8,16,36,0.85)",
            height=200,
            annotations=[dict(text="Sem dados de resultado primário para os países selecionados.", showarrow=False, font=dict(color="#94a3b8", size=13))],
        )
        return fig_vazia

    if criterio == "Maior déficit primeiro":
        dados_p.sort(key=lambda x: x["primario"])
    elif criterio == "Menor déficit primeiro":
        dados_p.sort(key=lambda x: x["primario"], reverse=True)
    elif criterio == "Maior juro primeiro":
        dados_p.sort(key=lambda x: (x["juros"] is None, -(x["juros"] or 0.0), x["primario"]))
    elif criterio == "Menor juro primeiro":
        dados_p.sort(key=lambda x: (x["juros"] is None, (x["juros"] or 0.0), x["primario"]))

    lim_eff = max(1, int(limite or len(dados_p)))
    dados_corte = dados_p[:lim_eff]
    dados_corte_inv = list(reversed(dados_corte))

    nomes_y = [d["nome"] for d in dados_corte_inv]
    vals_x = [d["primario"] for d in dados_corte_inv]
    cores = [("#ef4444" if v < 0 else "#22c55e") for v in vals_x]

    txt_custom = []
    for d in dados_corte_inv:
        res_lbl = "DÉFICIT" if d["primario"] < 0 else "SUPERÁVIT"
        jur_txt = f"{d['juros']:.2f}%" if d["juros"] is not None else "N/D"
        txt_custom.append(f"<b>{res_lbl}</b>: {d['primario']:+.2f}% | Juros: {jur_txt}")

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=nomes_y,
            x=vals_x,
            orientation="h",
            marker_color=cores,
            marker_line_width=0,
            customdata=txt_custom,
            hovertemplate="<b>%{y}</b><br>Primário: <b>%{x:+.2f}% do PIB</b><br>%{customdata}<extra></extra>",
        )
    )

    sub_escopo = f" · {escopo_lbl}" if escopo_lbl else ""
    alt_calc = max(420, len(dados_corte_inv) * 25 + 130)
    fig.update_layout(
        title=dict(
            text=f"<b>Ranking Global de Resultado Fiscal ({criterio}{sub_escopo})</b><br><span style='font-size:11.5px;color:#94a3b8;'>Vermelho = Déficit fiscal | Verde = Superávit primário - Valores em % do PIB ({len(dados_corte)} países)</span>",
            x=0.01,
            y=0.98,
            yanchor="top",
            font=dict(size=14, color="#f8fafc"),
        ),
        margin=dict(l=165, r=32, t=95, b=40),
        paper_bgcolor="rgba(5,12,28,0.88)",
        plot_bgcolor="rgba(8,16,36,0.85)",
        height=alt_calc,
        bargap=0.28,
        separators=",.",
        xaxis=dict(
            title=dict(text="Resultado Primário (% do PIB)", font=dict(size=11.5, color="#cbd5e1")),
            ticksuffix="%",
            zeroline=True,
            zerolinecolor="rgba(255,255,255,0.35)",
            zerolinewidth=1.4,
            showgrid=True,
            gridcolor="rgba(148,163,184,0.16)",
            griddash="dot",
            showline=True,
            linecolor="rgba(148,163,184,0.32)",
            color="#cbd5e1",
        ),
        yaxis=dict(
            tickfont=dict(size=11, color="#e2e8f0"),
            showgrid=False,
            showline=False,
            automargin=True,
        ),
    )
    return fig


def _continente_grafico(it: dict) -> str:
    grps = set(it.get("grupos") or [])
    reg = str(it.get("regiao") or "")
    if "América do Norte" in grps or "América Central/Caribe" in grps or "América do Norte" in reg or "Central" in reg:
        return "América do Norte"
    if "América do Sul" in grps or "América do Sul" in reg or "América Latina" in grps or "América Latina" in reg:
        return "América do Sul"
    if "Europa" in grps or "Europa" in reg:
        return "Europa"
    if "Ásia" in grps or "Oriente Médio" in grps or "Ásia" in reg or "Oriente Médio" in reg:
        return "Ásia"
    if "África" in grps or "África" in reg:
        return "África"
    if "Oceania" in grps or "Oceania" in reg:
        return "Oceania"
    return "Ásia"


_CORES_CONTINENTE = {
    "América do Norte": "#2563eb",
    "Europa": "#22c55e",
    "Ásia": "#f59e0b",
    "América do Sul": "#a855f7",
    "África": "#ef4444",
    "Oceania": "#06b6d4",
}

_PAISES_DESTAQUE_DISPERSAO = {
    "BRA", "USA", "CHN", "DEU", "JPN", "IND", "GBR", "FRA", "RUS", "TUR",
    "ARG", "MEX", "ZAF", "ZWE", "IRN", "TLS", "NOR", "KWT", "UKR", "AUS",
    "CAN", "KOR", "SAU", "IDN", "EGY", "NGA", "ITA", "ESP", "POL", "TUV",
}


def criar_fig_dispersao_juros_primario(
    itens_filtrados: list[dict],
    paises_destaque: list[str] | None = None,
) -> go.Figure:
    """Gráfico de dispersão por continente: Resultado Primário (% PIB) x Taxa de Juros (% a.a.)."""
    pts: list[dict] = []
    for it in itens_filtrados:
        cels = it.get("celulas") or {}
        p = (cels.get("primario") or {}).get("sort")
        j = (cels.get("juros") or {}).get("sort")
        if p is None or j is None or not isinstance(p, (int, float)) or not isinstance(j, (int, float)):
            continue
        pib_v = (cels.get("pib_total") or {}).get("sort")
        pib_f = float(pib_v) if isinstance(pib_v, (int, float)) and pib_v > 0 else 1e9
        sz = max(7.5, min(24.0, math.log10(max(1e8, pib_f) / 1e8) * 3.8))
        pts.append({
            "iso3": it["iso3"],
            "nome": it["nome_pt"],
            "cont": _continente_grafico(it),
            "x": float(p),
            "y": float(j),
            "pib": pib_f,
            "sz": sz,
            "hover": f"<b>{it['nome_pt']}</b> ({_continente_grafico(it)})<br>Primário: <b>{p:+.2f}% do PIB</b><br>Juros BC: <b>{j:.2f}% a.a.</b>",
        })

    if not pts:
        fig_v = go.Figure()
        fig_v.update_layout(
            paper_bgcolor="rgba(5,12,28,0.88)",
            plot_bgcolor="rgba(8,16,36,0.85)",
            height=220,
            annotations=[dict(text="Sem dados suficientes de Primário e Juros para os países selecionados.", showarrow=False, font=dict(color="#94a3b8", size=13))],
        )
        return fig_v

    xs_all = [d["x"] for d in pts]
    ys_all = [d["y"] for d in pts]
    span_x = max(1.0, max(xs_all) - min(xs_all))
    span_y = max(1.0, max(ys_all) - min(ys_all))

    dest_set = set(paises_destaque or [])
    mostrar_todos_rotulos = len(pts) <= 22

    # Seleciona rótulos sem sobreposição visual
    rotulados_coords: list[tuple[float, float]] = []
    if mostrar_todos_rotulos:
        cands_rot = pts
    elif dest_set:
        cands_rot = [d for d in pts if d["nome"] in dest_set or d["iso3"] in dest_set]
    else:
        cands_rot = sorted(
            pts,
            key=lambda d: (
                d["iso3"] in _PAISES_DESTAQUE_DISPERSAO,
                abs(d["x"]) > 10 or d["y"] > 12,
                d["pib"],
            ),
            reverse=True,
        )

    nomes_rotulados: set[str] = set()
    for d in cands_rot:
        nx, ny = d["x"] / span_x, d["y"] / span_y
        if not mostrar_todos_rotulos and not dest_set:
            if len(nomes_rotulados) >= 18:
                break
            if any(abs(nx - rx) < 0.085 and abs(ny - ry) < 0.095 for rx, ry in rotulados_coords):
                continue
        nomes_rotulados.add(d["iso3"])
        rotulados_coords.append((nx, ny))

    fig = go.Figure()
    ordem_cont = ["América do Norte", "Europa", "Ásia", "América do Sul", "África", "Oceania"]
    for cont in ordem_cont:
        sub = [d for d in pts if d["cont"] == cont]
        if not sub:
            continue
        cor = _CORES_CONTINENTE.get(cont, "#94a3b8")
        fig.add_trace(
            go.Scatter(
                x=[d["x"] for d in sub],
                y=[d["y"] for d in sub],
                mode="markers+text",
                name=cont,
                marker=dict(
                    size=[d["sz"] for d in sub],
                    color=cor,
                    opacity=0.88,
                    line=dict(color="rgba(255,255,255,0.75)", width=1.0),
                ),
                text=[("EUA" if d["iso3"] == "USA" else d["nome"]) if d["iso3"] in nomes_rotulados else "" for d in sub],
                textposition="top center",
                textfont=dict(size=10.5, color="#f1f5f9"),
                hovertemplate="%{customdata}<extra></extra>",
                customdata=[d["hover"] for d in sub],
            )
        )

    fig.update_layout(
        title=dict(
            text="<b>Dispersão: Déficit Primário x Taxa de Juros</b><br><span style='font-size:11.5px;color:#94a3b8;'>Relação entre resultado primário (% do PIB) e taxa básica de juros do Banco Central (tamanho = PIB Nominal)</span>",
            x=0.01,
            y=0.96,
            font=dict(size=14, color="#f8fafc"),
        ),
        margin=dict(l=52, r=24, t=72, b=44),
        paper_bgcolor="rgba(5,12,28,0.88)",
        plot_bgcolor="rgba(8,16,36,0.85)",
        height=440,
        separators=",.",
        xaxis=dict(
            title=dict(text="Resultado Primário (% do PIB) [Déficit ◄───► Superávit]", font=dict(size=11.5, color="#cbd5e1")),
            ticksuffix="%",
            zeroline=True,
            zerolinecolor="rgba(255,255,255,0.35)",
            zerolinewidth=1.4,
            showgrid=True,
            gridcolor="rgba(148,163,184,0.16)",
            griddash="dot",
            showline=True,
            linecolor="rgba(148,163,184,0.32)",
            color="#cbd5e1",
        ),
        yaxis=dict(
            title=dict(text="Taxa de Juros (% a.a.)", font=dict(size=11.5, color="#cbd5e1")),
            ticksuffix="%",
            zeroline=True,
            zerolinecolor="rgba(255,255,255,0.28)",
            showgrid=True,
            gridcolor="rgba(148,163,184,0.16)",
            griddash="dot",
            showline=True,
            linecolor="rgba(148,163,184,0.32)",
            color="#cbd5e1",
        ),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(size=11, color="#e2e8f0"),
            itemsizing="constant",
        ),
    )
    return fig


def _valor_indicador_macro(
    it: dict,
    col_k: str,
    em_brl: bool = False,
    usd_brl: float = 5.75,
    brl_ytd: float = 0.0,
) -> tuple[float | None, str]:
    cel = (it.get("celulas") or {}).get(col_k) or {}
    sv = cel.get("sort")
    if sv is None or not isinstance(sv, (int, float)):
        return None, "—"
    v = float(sv)
    txt = str(cel.get("txt") or f"{v:.2f}")
    if em_brl:
        if col_k == "pib_total":
            v = v * usd_brl
            txt = f"R$ {v / 1e12:.2f} Tri".replace(".", ",") if v >= 1e12 else f"R$ {v / 1e9:.1f} Bi".replace(".", ",")
        elif col_k == "pib_pc":
            v = v * usd_brl
            txt = f"R$ {v:,.0f}".replace(",", ".")
        elif col_k == "cambio_ytd":
            if it.get("moeda") == "BRL":
                v = 0.0
            else:
                v = (((1.0 + v / 100.0) / max(0.05, 1.0 + brl_ytd / 100.0)) - 1.0) * 100.0
            txt = f"{v:+.1f}%".replace(".", ",")
    return v, txt


def _familia_unidade_macro(col_k: str) -> str:
    if col_k == "pib_total":
        return "usd_total"
    if col_k == "pib_pc":
        return "usd_pc"
    if col_k == "cds_5y":
        return "bps"
    if col_k == "rating":
        return "rating"
    if col_k == "div_int_ext":
        return "pct_split"
    if col_k in ("reservas_imp", "reservas_cp", "prazo_venc"):
        return "ratio"
    return "pct"


def _fmt_curto_graf_macro(v: float | None, txt_full: str, col_k: str, em_brl: bool = False) -> str:
    if v is None or not math.isfinite(v):
        return ""
    pref = "R$" if em_brl else "$"
    if col_k == "pib_total":
        av = abs(v)
        if av >= 1e12:
            return f"{pref}{v / 1e12:.1f}T".replace(".", ",")
        if av >= 1e9:
            return f"{pref}{v / 1e9:.0f}B".replace(".", ",")
        if av >= 1e6:
            return f"{pref}{v / 1e6:.0f}M".replace(".", ",")
    elif col_k == "pib_pc" and abs(v) >= 1000:
        return f"{pref}{v / 1000:.1f}k".replace(".", ",")
    return txt_full


def _fmt_tick_eixo_macro(v: float, fam: str, em_brl: bool = False) -> str:
    pref = "R$ " if em_brl else "$ "
    if fam == "usd_total":
        if abs(v) < 1e-6:
            return f"{pref}0"
        if abs(v) >= 1e12:
            num = v / 1e12
            s = f"{num:.0f}" if abs(num - round(num)) < 0.05 else f"{num:.1f}"
            return f"{pref}{s.replace('.', ',')} Tri"
        if abs(v) >= 1e9:
            num = v / 1e9
            s = f"{num:.0f}" if abs(num - round(num)) < 0.05 else f"{num:.1f}"
            return f"{pref}{s.replace('.', ',')} Bi"
        return f"{pref}{v / 1e6:.0f} Mi"
    if fam == "usd_pc":
        if abs(v) < 1e-6:
            return f"{pref}0"
        if abs(v) >= 1000:
            return f"{pref}{v / 1000:.0f}k"
        return f"{pref}{v:.0f}"
    if fam in ("pct", "pct_split"):
        s = f"{v:.0f}" if abs(v - round(v)) < 0.05 else f"{v:.1f}"
        return f"{s.replace('.', ',')}%"
    if fam == "bps":
        return f"{v:.0f}"
    s = f"{v:.0f}" if abs(v - round(v)) < 0.05 else f"{v:.1f}"
    return s.replace(".", ",")


def _nice_ticks_linear(lo: float, hi: float, alvo_n: int = 5) -> list[float]:
    span = hi - lo
    if span <= 0:
        return [lo]
    step_raw = span / max(2, alvo_n - 1)
    mag = 10 ** math.floor(math.log10(step_raw))
    for m in (1.0, 2.0, 2.5, 5.0, 10.0):
        step = m * mag
        if step >= step_raw * 0.92:
            break
    ini = math.floor(lo / step) * step
    fim = math.ceil(hi / step) * step
    ticks = []
    cur = ini
    for _ in range(12):
        if cur > fim + step * 0.01:
            break
        if cur >= lo - step * 0.25 and cur <= hi + step * 0.25:
            ticks.append(0.0 if abs(cur) < step * 1e-9 else cur)
        cur += step
    return ticks or [lo, hi]


def _nice_ticks_log(min_pos: float, max_pos: float) -> list[float]:
    if min_pos <= 0 or max_pos <= 0:
        return []
    e_min = math.floor(math.log10(min_pos)) - 1
    e_max = math.ceil(math.log10(max_pos)) + 1
    cands = []
    for e in range(e_min, e_max + 1):
        base_p = 10.0 ** e
        for m in (1.0, 2.0, 5.0):
            v = m * base_p
            if min_pos * 0.45 <= v <= max_pos * 1.35:
                cands.append(v)
    if len(cands) > 7:
        cands = [v for v in cands if any(abs(v / (10.0 ** e) - m) < 1e-6 for e in range(e_min, e_max + 1) for m in (1.0, 3.0, 5.0))]
    if len(cands) > 7:
        cands = [v for v in cands if any(abs(v / (10.0 ** e) - 1.0) < 1e-6 for e in range(e_min, e_max + 1))]
    return cands


def _agrupar_indicadores_por_escala(
    inds: list[str],
    stats_ind: dict[str, dict],
    modo_escala: str,
) -> list[list[str]]:
    if len(inds) <= 1 or modo_escala in ("Normalizado (0–100%)", "Eixo único (Original)"):
        return [list(inds)]
    if modo_escala in ("1 Painel por indicador", "Grade 2 colunas (1 por indicador)"):
        return [[k] for k in inds]

    grupos: list[list[str]] = []
    for k in inds:
        st_k = stats_ind.get(k)
        if not st_k or not st_k["vals_validos"]:
            grupos.append([k])
            continue
        colocado = False
        for g in grupos:
            k_ref = g[0]
            st_ref = stats_ind.get(k_ref)
            if not st_ref or not st_ref["vals_validos"]:
                continue
            if st_k["fam"] != st_ref["fam"]:
                continue
            r_max = max(st_k["ref"], st_ref["ref"])
            r_min = max(1e-9, min(st_k["ref"], st_ref["ref"]))
            ratio = r_max / r_min
            # Limiar mais firme para evitar que séries de 100-200% achatem séries de 5-20%
            lim_ratio = 2.6 if (st_k["has_neg"] != st_ref["has_neg"]) else 3.2
            if ratio <= lim_ratio:
                g.append(k)
                colocado = True
                break
        if not colocado:
            grupos.append([k])
    return grupos


def _hex_to_rgba_macro(hex_c: str, alpha: float = 0.20) -> str:
    h = str(hex_c or "#38bdf8").lstrip("#")
    if len(h) == 6:
        try:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            return f"rgba({r},{g},{b},{alpha})"
        except Exception:
            pass
    return f"rgba(56,189,248,{alpha})"


def criar_fig_personalizado(
    itens: list[dict],
    tipo_grafico: str,
    indicadores: list[str],
    ind_x: str | None = None,
    ind_y: str | None = None,
    ind_tam: str | None = None,
    criterio_ord: str = "Maior primeiro",
    mostrar_valores: bool = True,
    em_brl: bool = False,
    usd_brl: float = 5.75,
    brl_ytd: float = 0.0,
    modo_escala: str = "Auto (Painéis por escala)",
    usar_log: bool = False,
    formatos_ind: dict[str, str] | None = None,
) -> go.Figure:
    """Construtor de gráfico personalizado com tratamento inteligente de escalas, outliers e formatos mistos."""
    mapa_lbl = {c["k"]: c["lbl"].replace("<br>", " ") for c in COLUNAS_MACRO}
    if em_brl:
        mapa_lbl["pib_total"] = "PIB Total (R$)"
        mapa_lbl["pib_pc"] = "PIB per Capita (R$)"
        mapa_lbl["cambio_ytd"] = "Câmbio YTD vs BRL"

    paleta = ["#38bdf8", "#ef4444", "#22c55e", "#f59e0b", "#a855f7", "#ec4899", "#14b8a6", "#f97316"]

    if not itens:
        fig_v = go.Figure()
        fig_v.update_layout(
            paper_bgcolor="rgba(5,12,28,0.88)",
            plot_bgcolor="rgba(8,16,36,0.85)",
            height=240,
            annotations=[dict(text="Selecione pelo menos 1 país para montar o gráfico.", showarrow=False, font=dict(color="#94a3b8", size=13))],
        )
        return fig_v

    if tipo_grafico == "Dispersão (X vs Y)":
        kx = ind_x or "primario"
        ky = ind_y or "juros"
        kt = ind_tam if (ind_tam and ind_tam != "Nenhum") else None
        lbl_x = mapa_lbl.get(kx, kx)
        lbl_y = mapa_lbl.get(ky, ky)
        fig = go.Figure()
        pts_d = []
        for it in itens:
            vx, tx = _valor_indicador_macro(it, kx, em_brl, usd_brl, brl_ytd)
            vy, ty = _valor_indicador_macro(it, ky, em_brl, usd_brl, brl_ytd)
            if vx is None or vy is None:
                continue
            vt_val = None
            vt_txt = ""
            if kt:
                vt_val, vt_txt = _valor_indicador_macro(it, kt, em_brl, usd_brl, brl_ytd)
            pts_d.append({
                "nome": it["nome_pt"],
                "cont": _continente_grafico(it),
                "x": vx, "y": vy, "vt": vt_val, "sz": 13.0,
                "hover": f"<b>{it['nome_pt']}</b><br>{lbl_x}: <b>{tx}</b><br>{lbl_y}: <b>{ty}</b>" + (f"<br>{mapa_lbl.get(kt, kt)}: <b>{vt_txt}</b>" if kt and vt_val is not None else ""),
            })
        if not pts_d:
            fig.update_layout(paper_bgcolor="rgba(5,12,28,0.88)", plot_bgcolor="rgba(8,16,36,0.85)", height=240, annotations=[dict(text="Sem dados numéricos suficientes para os eixos escolhidos.", showarrow=False, font=dict(color="#94a3b8", size=13))])
            return fig

        # Dimensionamento proporcional das bolhas sem saturar grandes magnitudes
        if kt:
            vts_pos = [abs(d["vt"]) for d in pts_d if d["vt"] is not None]
            if vts_pos and max(vts_pos) > min(vts_pos):
                use_log_sz = (min(vts_pos) > 0 and (max(vts_pos) / min(vts_pos)) > 20.0)
                t_vals = [math.log10(abs(v)) if use_log_sz else abs(v) for v in vts_pos]
                t_mn, t_mx = min(t_vals), max(t_vals)
                for d in pts_d:
                    if d["vt"] is not None and t_mx > t_mn:
                        tv = math.log10(abs(d["vt"])) if use_log_sz else abs(d["vt"])
                        d["sz"] = 10.0 + 24.0 * ((tv - t_mn) / (t_mx - t_mn))

        log_x = bool(usar_log and all(d["x"] > 0 for d in pts_d))
        log_y = bool(usar_log and all(d["y"] > 0 for d in pts_d))

        for cont in ["América do Norte", "Europa", "Ásia", "América do Sul", "África", "Oceania"]:
            sub = [d for d in pts_d if d["cont"] == cont]
            if not sub:
                continue
            fig.add_trace(
                go.Scatter(
                    x=[d["x"] for d in sub],
                    y=[d["y"] for d in sub],
                    mode="markers+text" if (mostrar_valores and len(pts_d) <= 45) else "markers",
                    name=cont,
                    marker=dict(size=[d["sz"] for d in sub], color=_CORES_CONTINENTE.get(cont, "#38bdf8"), opacity=0.88, line=dict(color="rgba(255,255,255,0.75)", width=1)),
                    text=[d["nome"] for d in sub],
                    textposition="top center",
                    textfont=dict(size=10, color="#f1f5f9"),
                    hovertemplate="%{customdata}<extra></extra>",
                    customdata=[d["hover"] for d in sub],
                )
            )
        fig.update_layout(
            title=dict(text=f"<b>Gráfico Personalizado: {lbl_x} × {lbl_y}</b>", x=0.01, y=0.96, font=dict(size=14, color="#f8fafc")),
            margin=dict(l=58, r=24, t=64, b=48),
            paper_bgcolor="rgba(5,12,28,0.88)",
            plot_bgcolor="rgba(8,16,36,0.85)",
            height=450,
            separators=",.",
            xaxis=dict(
                title=lbl_x + (" (escala log)" if log_x else ""),
                type="log" if log_x else "linear",
                showgrid=True, gridcolor="rgba(148,163,184,0.16)", griddash="dot",
                showline=True, linecolor="rgba(148,163,184,0.32)",
                zeroline=not log_x, zerolinecolor="rgba(255,255,255,0.28)", color="#cbd5e1",
            ),
            yaxis=dict(
                title=lbl_y + (" (escala log)" if log_y else ""),
                type="log" if log_y else "linear",
                showgrid=True, gridcolor="rgba(148,163,184,0.16)", griddash="dot",
                showline=True, linecolor="rgba(148,163,184,0.32)",
                zeroline=not log_y, zerolinecolor="rgba(255,255,255,0.28)", color="#cbd5e1",
            ),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1, font=dict(size=11, color="#e2e8f0")),
        )
        return fig

    inds = [k for k in (indicadores or []) if k in mapa_lbl]
    if not inds:
        fig_v = go.Figure()
        fig_v.update_layout(paper_bgcolor="rgba(5,12,28,0.88)", plot_bgcolor="rgba(8,16,36,0.85)", height=220, annotations=[dict(text="Selecione pelo menos 1 indicador.", showarrow=False, font=dict(color="#94a3b8", size=13))])
        return fig_v

    # Ordena países com base no 1º indicador ou nome
    ind_ref = inds[0]
    def _ord_key(it):
        v, _ = _valor_indicador_macro(it, ind_ref, em_brl, usd_brl, brl_ytd)
        if criterio_ord == "Alfabética":
            return (0, it["nome_pt"].lower())
        if v is None:
            return (1, 0.0)
        return (0, -v if criterio_ord == "Maior primeiro" else v)

    itens_ord = sorted(itens, key=_ord_key)
    itens_val = [
        it for it in itens_ord
        if any(_valor_indicador_macro(it, k, em_brl, usd_brl, brl_ytd)[0] is not None for k in inds)
    ]
    if not itens_val:
        fig_v = go.Figure()
        fig_v.update_layout(paper_bgcolor="rgba(5,12,28,0.88)", plot_bgcolor="rgba(8,16,36,0.85)", height=220, annotations=[dict(text="Sem dados numéricos disponíveis para os países/indicadores escolhidos.", showarrow=False, font=dict(color="#94a3b8", size=13))])
        return fig_v

    if tipo_grafico == "Mapa de Calor":
        z_mat = []
        txt_mat = []
        for k in inds:
            row_z, row_t = [], []
            vals_k = []
            for it in itens_val:
                v, t = _valor_indicador_macro(it, k, em_brl, usd_brl, brl_ytd)
                row_z.append(v)
                row_t.append(t)
                if v is not None:
                    vals_k.append(v)
            if vals_k and max(vals_k) > min(vals_k):
                mn, mx = min(vals_k), max(vals_k)
                if usar_log and mn > 0:
                    l_mn, l_mx = math.log10(mn), math.log10(mx)
                    row_z = [((math.log10(v) - l_mn) / (l_mx - l_mn)) if v is not None else None for v in row_z]
                else:
                    row_z = [((v - mn) / (mx - mn)) if v is not None else None for v in row_z]
            elif vals_k:
                row_z = [0.5 if v is not None else None for v in row_z]
            z_mat.append(row_z)
            txt_mat.append(row_t)

        fig = go.Figure(
            data=go.Heatmap(
                z=z_mat,
                x=[it["nome_pt"] for it in itens_val],
                y=[mapa_lbl[k] for k in inds],
                text=txt_mat,
                texttemplate="%{text}" if mostrar_valores else None,
                textfont=dict(size=12 if len(itens_val) <= 14 else 10.5, color="#f8fafc"),
                xgap=2,
                ygap=2,
                colorscale=[[0.0, "#1e3a8a"], [0.5, "#0284c7"], [1.0, "#ef4444"]],
                showscale=False,
                hovertemplate="<b>%{x}</b><br>%{y}: <b>%{text}</b><extra></extra>",
            )
        )
        fig.update_layout(
            title=dict(text="<b>Mapa de Calor Comparativo (Países × Indicadores)</b>" + (" · Escala Log" if usar_log else ""), x=0.01, y=0.96, font=dict(size=14, color="#f8fafc")),
            margin=dict(l=175, r=24, t=60, b=68),
            paper_bgcolor="rgba(5,12,28,0.88)",
            plot_bgcolor="rgba(8,16,36,0.85)",
            height=max(360, len(inds) * 52 + 130),
            separators=",.",
            xaxis=dict(tickfont=dict(size=11.5, color="#e2e8f0"), tickangle=-20),
            yaxis=dict(tickfont=dict(size=11.5, color="#e2e8f0"), autorange="reversed"),
        )
        return fig

    eh_horiz = (tipo_grafico == "Barras Horizontais")
    itens_plot = list(reversed(itens_val)) if eh_horiz else itens_val
    nomes_p = [it["nome_pt"] for it in itens_plot]

    # Coleta séries e estatísticas de escala por indicador
    series_ind: dict[str, dict] = {}
    for k in inds:
        vals, txts_full, txts_curto = [], [], []
        for it in itens_plot:
            v, t = _valor_indicador_macro(it, k, em_brl, usd_brl, brl_ytd)
            vals.append(v)
            txts_full.append(t if v is not None else "—")
            txts_curto.append(_fmt_curto_graf_macro(v, t, k, em_brl) if v is not None else "")
        vals_val = [v for v in vals if v is not None and math.isfinite(v)]
        mn = min(vals_val) if vals_val else 0.0
        mx = max(vals_val) if vals_val else 0.0
        max_abs = max(abs(mn), abs(mx)) if vals_val else 0.0
        series_ind[k] = {
            "vals": vals,
            "txts_full": txts_full,
            "txts_curto": txts_curto,
            "vals_validos": vals_val,
            "min": mn,
            "max": mx,
            "ref": max(max_abs, mx - mn, 1e-9),
            "has_neg": (mn < 0),
            "fam": _familia_unidade_macro(k),
        }

    eh_misto = (tipo_grafico == "Misto (Barras + Linhas)")
    def _fmt_tipo_ind(k_i: str) -> str:
        if tipo_grafico == "Linhas":
            return "Linha"
        if eh_horiz:
            return "Barra"
        if not eh_misto:
            return "Barra"
        raw_f = str((formatos_ind or {}).get(k_i) or "").lower()
        if "lin" in raw_f:
            return "Linha"
        if "área" in raw_f or "area" in raw_f:
            return "Área"
        if "bar" in raw_f:
            return "Barra"
        return "Linha" if k_i in ("juros", "juro_real", "inflacao", "desemprego", "dif_rg", "cds_5y", "rating") else "Barra"

    fmt_por_k = {k: _fmt_tipo_ind(k) for k in inds}

    eh_normalizado = (modo_escala == "Normalizado (0–100%)")
    eh_duplo_manual = (eh_misto and modo_escala == "Eixo duplo (Y1 + Y2)" and len(inds) >= 2)
    grupos_auto = _agrupar_indicadores_por_escala(inds, series_ind, "Auto (Painéis por escala)")

    # Em modo Misto + Auto com exatamente 2 escalas onde um grupo não tem barras, mescla em Eixo Duplo (Y1 + Y2)
    eh_duplo_auto = False
    if eh_misto and modo_escala == "Auto (Painéis por escala)" and len(grupos_auto) == 2:
        g0_tem_bar = any(fmt_por_k[k] == "Barra" for k in grupos_auto[0])
        g1_tem_bar = any(fmt_por_k[k] == "Barra" for k in grupos_auto[1])
        if not (g0_tem_bar and g1_tem_bar):
            eh_duplo_auto = True

    eh_duplo = (eh_duplo_manual or eh_duplo_auto)
    if eh_duplo:
        if len(grupos_auto) == 2:
            g0_bar = any(fmt_por_k[k] == "Barra" for k in grupos_auto[0])
            g1_bar = any(fmt_por_k[k] == "Barra" for k in grupos_auto[1])
            if g1_bar and not g0_bar:
                grupos_y2 = [grupos_auto[1], grupos_auto[0]]
            else:
                grupos_y2 = [grupos_auto[0], grupos_auto[1]]
        else:
            g_bars = [k for k in inds if fmt_por_k[k] == "Barra"]
            g_lines = [k for k in inds if fmt_por_k[k] != "Barra"]
            if g_bars and g_lines:
                grupos_y2 = [g_bars, g_lines]
            else:
                grupos_y2 = [[inds[0]], inds[1:]]
        grupos = [list(inds)]
    elif modo_escala == "Eixo duplo (Y1 + Y2)":
        grupos = _agrupar_indicadores_por_escala(inds, series_ind, "Auto (Painéis por escala)")
        grupos_y2 = []
    else:
        grupos = _agrupar_indicadores_por_escala(inds, series_ind, modo_escala)
        grupos_y2 = []

    n_paineis = len(grupos)
    eh_grade = (modo_escala == "Grade 2 colunas (1 por indicador)" and n_paineis >= 2 and not eh_duplo)
    n_cols = 2 if eh_grade else 1
    n_rows = math.ceil(n_paineis / 2) if eh_grade else n_paineis

    titulos_paineis: list[str] = []
    if n_paineis > 1:
        for g in grupos:
            lbl_g = " · ".join(mapa_lbl[k] for k in g)
            vals_g = [v for k in g for v in series_ind[k]["vals_validos"]]
            g_log = bool(usar_log and vals_g and min(vals_g) > 0)
            if g_log:
                lbl_g += " (escala log)"
            titulos_paineis.append(lbl_g)

    if eh_duplo:
        fig = make_subplots(rows=1, cols=1, specs=[[{"secondary_y": True}]])
    elif n_paineis > 1:
        v_sp = min(0.11 if not eh_grade else 0.14, 0.28 / max(1, n_rows - 1))
        fig = make_subplots(
            rows=n_rows,
            cols=n_cols,
            shared_xaxes=(not eh_horiz and not eh_grade),
            shared_yaxes=False,
            horizontal_spacing=0.11 if eh_horiz else 0.075,
            vertical_spacing=v_sp,
            subplot_titles=titulos_paineis,
        )
    else:
        fig = make_subplots(rows=1, cols=1)

    cor_por_k = {k: paleta[idx_i % len(paleta)] for idx_i, k in enumerate(inds)}

    def _montar_axis_kw(vals_eixo: list[float], fam_e: str, eh_log_e: bool, base_e: float | None, pos_txt_e: str, eh_linha_only: bool, eh_sec_y2: bool = False) -> dict:
        kw_e: dict = dict(
            showgrid=(not eh_sec_y2),
            gridcolor="rgba(148,163,184,0.16)",
            griddash="dot",
            showline=True,
            linecolor="rgba(148,163,184,0.32)",
            color="#93c5fd" if eh_sec_y2 else "#cbd5e1",
            tickfont=dict(size=11, color="#93c5fd" if eh_sec_y2 else "#cbd5e1"),
        )
        if eh_normalizado and not eh_duplo:
            kw_e.update(
                autorange=False,
                range=[0, 116],
                zeroline=True,
                zerolinecolor="rgba(255,255,255,0.35)",
                tickvals=[0, 25, 50, 75, 100],
                ticktext=["0", "25", "50", "75", "100"],
                title=dict(text="Escala relativa (0–100)", font=dict(size=11, color="#94a3b8")) if not eh_horiz else dict(text="Escala 0–100", font=dict(size=11, color="#94a3b8")),
            )
        elif eh_log_e and vals_eixo and base_e is not None:
            mn_p, mx_p = min(vals_eixo), max(vals_eixo)
            lo_log = mn_p * 0.72 if eh_linha_only else base_e
            hi_log = mx_p * (1.45 if pos_txt_e == "outside" else 1.25)
            tks_log = _nice_ticks_log(mn_p, mx_p)
            kw_e.update(
                type="log",
                autorange=False,
                range=[math.log10(lo_log), math.log10(hi_log)],
                zeroline=False,
            )
            if tks_log:
                kw_e["tickvals"] = tks_log
                kw_e["ticktext"] = [_fmt_tick_eixo_macro(tv, fam_e, em_brl) for tv in tks_log]
        elif vals_eixo:
            mn_p, mx_p = min(vals_eixo), max(vals_eixo)
            span_p = max(mx_p - mn_p, abs(mx_p) * 0.2, 1.0)
            pad_hi = span_p * (0.24 if pos_txt_e == "outside" else 0.14)
            pad_lo = span_p * (0.22 if (mn_p < 0 and pos_txt_e == "outside") else 0.12)
            lo_lin = 0.0 if mn_p >= 0 else (mn_p - pad_lo)
            hi_lin = 0.0 if mx_p <= 0 else (mx_p + pad_hi)
            if hi_lin <= lo_lin:
                hi_lin = lo_lin + 1.0
            tks_lin = _nice_ticks_linear(lo_lin, hi_lin, alvo_n=5)
            kw_e.update(
                autorange=False,
                range=[lo_lin, hi_lin],
                zeroline=(not eh_sec_y2),
                zerolinecolor="rgba(255,255,255,0.4)",
                zerolinewidth=1.2,
                tickvals=tks_lin,
                ticktext=[_fmt_tick_eixo_macro(tv, fam_e, em_brl) for tv in tks_lin],
            )
        return kw_e

    for p_idx, g in enumerate(grupos):
        r_pos = ((p_idx // 2) + 1) if eh_grade else (p_idx + 1)
        c_pos = ((p_idx % 2) + 1) if eh_grade else 1

        # Em eixo duplo, cada lado (Y1 e Y2) tem seu próprio cálculo log/base
        y2_set = set(grupos_y2[1]) if (eh_duplo and len(grupos_y2) == 2) else set()
        vals_y1_all = [v for k in g if k not in y2_set for v in series_ind[k]["vals_validos"]]
        vals_y2_all = [v for k in g if k in y2_set for v in series_ind[k]["vals_validos"]]

        y1_log = bool((not eh_normalizado) and usar_log and vals_y1_all and min(vals_y1_all) > 0)
        y2_log = bool((not eh_normalizado) and usar_log and vals_y2_all and min(vals_y2_all) > 0)
        base_y1 = (min(vals_y1_all) * 0.55) if (y1_log and vals_y1_all) else None
        base_y2 = (min(vals_y2_all) * 0.55) if (y2_log and vals_y2_all) else None

        n_bars_panel = len(nomes_p) * max(1, sum(1 for k in g if fmt_por_k[k] == "Barra"))
        if not mostrar_valores:
            pos_txt_bar = "none"
        elif n_bars_panel <= 36:
            pos_txt_bar = "outside"
        elif n_bars_panel <= 64:
            pos_txt_bar = "auto"
        else:
            pos_txt_bar = "none"

        for k in g:
            st_k = series_ind[k]
            vals_orig = st_k["vals"]
            txts_full = st_k["txts_full"]
            txts_curto = st_k["txts_curto"]
            cor_i = cor_por_k[k]
            fmt_k = fmt_por_k[k]
            is_sec = (k in y2_set)

            if eh_normalizado and not eh_duplo:
                vals_v_k = st_k["vals_validos"]
                mn_k = min(vals_v_k) if vals_v_k else 0.0
                mx_k = max(vals_v_k) if vals_v_k else 0.0
                if vals_v_k and mx_k > mn_k:
                    if usar_log and mn_k > 0:
                        l_mn, l_mx = math.log10(mn_k), math.log10(mx_k)
                        vals_plot = [
                            (8.0 + 92.0 * (math.log10(v) - l_mn) / (l_mx - l_mn)) if v is not None else None
                            for v in vals_orig
                        ]
                    else:
                        vals_plot = [
                            (8.0 + 92.0 * (v - mn_k) / (mx_k - mn_k)) if v is not None else None
                            for v in vals_orig
                        ]
                else:
                    vals_plot = [(50.0 if v is not None else None) for v in vals_orig]
                hv_extra = [
                    f"{tf} (índice {vp:.0f}/100)" if (v is not None and vp is not None) else "—"
                    for v, vp, tf in zip(vals_orig, vals_plot, txts_full)
                ]
            else:
                vals_plot = vals_orig
                hv_extra = txts_full

            if len(inds) == 1 and k in ("primario", "nominal", "pib_2026", "cambio_ytd", "conta_corrente", "juro_real"):
                cor_bar = [("#ef4444" if (v is not None and v < 0) else "#22c55e") for v in vals_orig]
            else:
                cor_bar = cor_i

            add_kw = {"row": r_pos, "col": c_pos}
            if eh_duplo:
                add_kw["secondary_y"] = is_sec

            if fmt_k in ("Linha", "Área"):
                eh_area = (fmt_k == "Área")
                n_lines_side = sum(1 for kk in g if ((kk in y2_set) == is_sec) and fmt_por_k[kk] in ("Linha", "Área"))
                fig.add_trace(
                    go.Scatter(
                        x=nomes_p,
                        y=vals_plot,
                        mode="lines+markers+text" if (mostrar_valores and len(nomes_p) <= 18 and n_lines_side <= 2) else "lines+markers",
                        name=mapa_lbl[k] + (" (Y2)" if (eh_duplo and is_sec) else ""),
                        legendgroup=k,
                        line=dict(color=cor_i, width=2.7),
                        marker=dict(size=7.5, color=cor_i, line=dict(color="#e0f2fe", width=1)),
                        fill="tozeroy" if eh_area else None,
                        fillcolor=_hex_to_rgba_macro(cor_i, 0.22) if eh_area else None,
                        text=txts_curto if mostrar_valores else None,
                        textposition="top center",
                        textfont=dict(size=10.5, color="#e2e8f0"),
                        customdata=hv_extra,
                        hovertemplate=f"<b>%{{x}}</b><br>{mapa_lbl[k]}: <b>%{{customdata}}</b><extra></extra>",
                    ),
                    **add_kw,
                )
            else:
                lado_log = y2_log if is_sec else y1_log
                lado_base = base_y2 if is_sec else base_y1
                if lado_log and lado_base is not None:
                    vals_bar = [(v - lado_base) if v is not None else None for v in vals_plot]
                    bar_base = lado_base
                else:
                    vals_bar = vals_plot
                    bar_base = None

                fig.add_trace(
                    go.Bar(
                        x=vals_bar if eh_horiz else nomes_p,
                        y=nomes_p if eh_horiz else vals_bar,
                        base=bar_base,
                        orientation="h" if eh_horiz else "v",
                        name=mapa_lbl[k] + (" (Y2)" if (eh_duplo and is_sec) else ""),
                        legendgroup=k,
                        marker=dict(color=cor_bar, opacity=0.92 if eh_duplo else 0.95, line=dict(width=0)),
                        text=txts_curto if pos_txt_bar != "none" else None,
                        textposition=pos_txt_bar,
                        cliponaxis=False,
                        textfont=dict(size=10.5 if len(nomes_p) > 8 else 11.5, color="#e2e8f0"),
                        customdata=hv_extra,
                        hovertemplate=f"<b>%{{{'y' if eh_horiz else 'x'}}}</b><br>{mapa_lbl[k]}: <b>%{{customdata}}</b><extra></extra>",
                    ),
                    **add_kw,
                )

        # Configura eixo(s) do painel atual
        y1_keys = [k for k in g if k not in y2_set] or g
        fam_y1 = series_ind[y1_keys[0]]["fam"]
        y1_linhas_only = all(fmt_por_k[k] != "Barra" for k in y1_keys)
        axis_kw_y1 = _montar_axis_kw(vals_y1_all, fam_y1, y1_log, base_y1, pos_txt_bar, y1_linhas_only, eh_sec_y2=False)

        if eh_duplo and vals_y2_all:
            y2_keys = [k for k in g if k in y2_set]
            fam_y2 = series_ind[y2_keys[0]]["fam"]
            y2_linhas_only = all(fmt_por_k[k] != "Barra" for k in y2_keys)
            axis_kw_y2 = _montar_axis_kw(vals_y2_all, fam_y2, y2_log, base_y2, pos_txt_bar, y2_linhas_only, eh_sec_y2=True)
            axis_kw_y1["title"] = dict(text=" · ".join(mapa_lbl[k] for k in y1_keys[:2]), font=dict(size=11, color="#cbd5e1"))
            axis_kw_y2["title"] = dict(text=" · ".join(mapa_lbl[k] for k in y2_keys[:2]), font=dict(size=11, color="#93c5fd"))
            fig.update_yaxes(**axis_kw_y1, automargin=True, row=1, col=1, secondary_y=False)
            fig.update_yaxes(**axis_kw_y2, automargin=True, row=1, col=1, secondary_y=True)
            fig.update_xaxes(
                showgrid=True,
                gridcolor="rgba(148,163,184,0.14)",
                griddash="dot",
                showline=True,
                linecolor="rgba(148,163,184,0.32)",
                color="#cbd5e1",
                tickfont=dict(size=11, color="#e2e8f0"),
                tickangle=-25 if len(nomes_p) > 8 else 0,
                row=1,
                col=1,
            )
        elif eh_horiz:
            fig.update_xaxes(**axis_kw_y1, row=r_pos, col=c_pos)
            fig.update_yaxes(
                showgrid=False,
                showline=True,
                linecolor="rgba(148,163,184,0.32)",
                color="#e2e8f0",
                tickfont=dict(size=11.5, color="#e2e8f0"),
                automargin=True,
                row=r_pos,
                col=c_pos,
            )
        else:
            fig.update_yaxes(**axis_kw_y1, automargin=True, row=r_pos, col=c_pos)
            fig.update_xaxes(
                showgrid=True,
                gridcolor="rgba(148,163,184,0.14)",
                griddash="dot",
                showline=True,
                linecolor="rgba(148,163,184,0.32)",
                color="#cbd5e1",
                tickfont=dict(size=11 if not eh_grade else 10.5, color="#e2e8f0"),
                tickangle=-25 if (len(nomes_p) > 8 or eh_grade) else 0,
                row=r_pos,
                col=c_pos,
            )

    if eh_horiz:
        if eh_grade:
            alt_calc = min(1950, n_rows * max(255, len(nomes_p) * 30 + 60) + 125)
        else:
            alt_paineis = sum(max(245, len(nomes_p) * (20 + 7 * len(g)) + 65) for g in grupos)
            alt_calc = min(2100, alt_paineis + 125)
    else:
        if n_rows == 1:
            alt_calc = 470
        elif n_rows == 2:
            alt_calc = 640
        else:
            alt_calc = min(1750, n_rows * 295 + 125)

    tit_inds = " · ".join(mapa_lbl[k] for k in inds[:3]) + ("..." if len(inds) > 3 else "")
    tags_tit = []
    if eh_misto:
        tags_tit.append("Misto")
    if eh_duplo:
        tags_tit.append("Eixo duplo Y1+Y2")
    elif eh_normalizado:
        tags_tit.append("Normalizado 0–100%")
    elif eh_grade:
        tags_tit.append(f"Grade 2 colunas · {n_paineis} painéis")
    elif n_paineis > 1:
        tags_tit.append(f"{n_paineis} painéis por escala")
    if usar_log and not eh_normalizado:
        tags_tit.append("Log")
    suf_tit = f"  <span style='font-size:11px;color:#94a3b8;font-weight:400;'>({', '.join(tags_tit)})</span>" if tags_tit else ""

    top_m = 122 if (n_paineis > 1 and len(inds) > 3) else (106 if n_paineis > 1 else 78)
    fig.update_layout(
        title=dict(text=f"<b>Gráfico Personalizado: {tit_inds}</b>{suf_tit}", x=0.01, y=0.988 if n_paineis > 1 else 0.97, font=dict(size=14, color="#f8fafc")),
        margin=dict(l=145 if eh_horiz else 64, r=64 if eh_duplo else 28, t=top_m, b=66 if not eh_horiz else 44),
        paper_bgcolor="rgba(5,12,28,0.88)",
        plot_bgcolor="rgba(8,16,36,0.85)",
        height=alt_calc,
        barmode="group",
        bargap=0.22,
        bargroupgap=0.08,
        separators=",.",
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02 if n_paineis == 1 else 1.055,
            xanchor="right",
            x=1,
            font=dict(size=11, color="#e2e8f0"),
            itemsizing="constant",
        ),
    )

    # Estiliza títulos dos painéis (subplot_titles) sem colidir com legenda ou eixos
    for ann in (fig.layout.annotations or []):
        ann.update(font=dict(size=12, color="#f1f5f9"), yshift=2)

    return fig


# ----------------------------------------------------------------------
# ESTÚDIO LIVRE DE GRÁFICOS (QUALQUER TEMA, INDICADORES E MANIPULAÇÃO)
# ----------------------------------------------------------------------

_PALETA_ESTUDIO = [
    "#38bdf8", "#22c55e", "#f59e0b", "#ef4444", "#a855f7",
    "#ec4899", "#14b8a6", "#f97316", "#84cc16", "#60a5fa",
]


def _slug_chave_estudio(nome: str, usadas: set[str]) -> str:
    base = _norm_m(nome).replace(" ", "_")
    base = re.sub(r"[^a-z0-9_]", "", base).strip("_") or "ind"
    if base[0].isdigit():
        base = f"i_{base}"
    cand = base
    n = 2
    while cand in usadas:
        cand = f"{base}_{n}"
        n += 1
    usadas.add(cand)
    return cand


def _detectar_fmt_unidade(nome: str, raw_vals: list) -> tuple[str, str, int]:
    """Infere formato ('num', 'pct', 'usd', 'brl'), unidade e casas decimais."""
    n_low = _norm_m(nome)
    amostras = [str(v) for v in raw_vals if v is not None and str(v).strip()]
    joined = " ".join(amostras[:12]).lower()
    if "%" in nome or "%" in joined or any(k in n_low for k in ("taxa", "percent", "pib_cresc", "inflac", "juro", "desemp", "margem", "yield", "cresc", "carga")):
        return "pct", "%", 1
    if "r$" in nome.lower() or "r$" in joined or "brl" in n_low:
        return "brl", "R$", 2
    if "us$" in nome.lower() or "$" in nome or "usd" in joined or "dolar" in n_low or "pib" in n_low:
        return "usd", "US$", 2
    return "num", "", 2


def _fmt_valor_estudio(v: float | None, formato: str = "num", unidade: str = "", casas: int = 2) -> str:
    if v is None or not math.isfinite(v):
        return "—"
    c = max(0, min(4, int(casas)))
    if formato == "pct":
        return f"{v:.{c}f}%".replace(".", ",")
    if formato in ("usd", "brl"):
        pref = "R$ " if formato == "brl" else "US$ "
        av = abs(v)
        sinal = "-" if v < 0 else ""
        if av >= 1e12:
            return f"{sinal}{pref}{av / 1e12:.2f} Tri".replace(".", ",")
        if av >= 1e9:
            return f"{sinal}{pref}{av / 1e9:.2f} Bi".replace(".", ",")
        if av >= 1e6:
            return f"{sinal}{pref}{av / 1e6:.1f} Mi".replace(".", ",")
        return f"{sinal}{pref}{av:,.{c}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    av = abs(v)
    if av >= 1e9:
        sinal = "-" if v < 0 else ""
        if av >= 1e12:
            txt = f"{sinal}{av / 1e12:.2f} Tri".replace(".", ",")
        else:
            txt = f"{sinal}{av / 1e9:.2f} Bi".replace(".", ",")
    elif abs(v - round(v)) < 1e-6 and c == 0:
        txt = f"{v:,.0f}".replace(",", ".")
    else:
        txt = f"{v:,.{c}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if unidade and unidade not in ("%", "R$", "US$"):
        return f"{txt} {unidade}".strip()
    return txt


def _fmt_curto_estudio(v: float | None, formato: str = "num", unidade: str = "", casas: int = 1) -> str:
    if v is None or not math.isfinite(v):
        return ""
    av = abs(v)
    sinal = "-" if v < 0 else ""
    pref = "R$" if formato == "brl" else ("$" if formato == "usd" else "")
    if av >= 1e12:
        return f"{sinal}{pref}{av / 1e12:.1f}T".replace(".", ",")
    if av >= 1e9:
        return f"{sinal}{pref}{av / 1e9:.1f}B".replace(".", ",")
    if av >= 1e6:
        return f"{sinal}{pref}{av / 1e6:.1f}M".replace(".", ",")
    if av >= 1e4 and formato in ("usd", "brl"):
        return f"{sinal}{pref}{av / 1e3:.1f}k".replace(".", ",")
    return _fmt_valor_estudio(v, formato=formato, unidade=unidade, casas=casas)


def gerar_prompt_estudio_livre(
    tema: str,
    o_que_analisar: str = "",
    indicadores_txt: str = "",
    tipo_grafico: str = "Barras Verticais",
    qtd_itens: int = 12,
    periodo_ref: str = "",
) -> tuple[str, dict]:
    """Gera um prompt universal pronto para o Google AI Studio (com Web Search) para qualquer assunto/tema."""
    tema_limpo = (tema or "").strip() or "Comparação de indicadores econômicos e estruturais"
    alvo_limpo = (o_que_analisar or "").strip()
    inds_limpo = (indicadores_txt or "").strip()
    per_limpo = (periodo_ref or "").strip() or f"dados mais recentes disponíveis ({ANO_ALVO_MACRO} ou último oficial)"

    if alvo_limpo:
        bloco_itens = f"Itens / entidades / períodos a analisar (eixo principal): {alvo_limpo}"
    else:
        bloco_itens = (
            f"Itens / entidades / períodos a analisar: selecione os {max(3, int(qtd_itens))} principais/mais relevantes "
            "itens para esse tema."
        )

    if inds_limpo:
        bloco_inds = (
            f"Indicadores / métricas obrigatórios a coletar para cada item: {inds_limpo}\n"
            "(Crie chaves snake_case curtas em ASCII sem acentos para cada indicador, e preencha também o campo 'nome', 'unidade' e 'formato' na lista 'indicadores'.)"
        )
    else:
        bloco_inds = (
            "Indicadores / métricas: escolha de 3 a 6 indicadores numéricos altamente relevantes para o tema "
            "(ex.: valores absolutos, percentuais, taxas, índices ou variações comparáveis)."
        )

    prompt = (
        "Ative a pesquisa na web (Google Search) e colete dados REAIS, OFICIAIS e CONFIÁVEIS sobre o tema abaixo.\n\n"
        f"TEMA / OBJETIVO DO GRÁFICO: {tema_limpo}\n"
        f"TIPO DE VISUALIZAÇÃO DESEJADO: {tipo_grafico}\n"
        f"PERÍODO DE REFERÊNCIA: {per_limpo}\n"
        f"{bloco_itens}\n"
        f"{bloco_inds}\n\n"
        "REGRAS DE FORMATO (OBRIGATÓRIO):\n"
        "1. Responda SOMENTE com um único bloco ```json contendo um objeto JSON válido (sem texto antes/depois e sem tabela Markdown).\n"
        "2. Use EXATAMENTE esta estrutura JSON:\n"
        "```json\n"
        "{\n"
        '  "titulo": "Título claro e informativo do gráfico",\n'
        '  "subtitulo": "Fonte resumida e período de referência",\n'
        '  "eixo_label": "Nome da categoria do eixo principal (ex: País, Empresa, Ano, Estado)",\n'
        '  "indicadores": [\n'
        '    {"chave": "indicador_1", "nome": "Nome legível do indicador", "unidade": "%", "formato": "pct", "casas": 1},\n'
        '    {"chave": "indicador_2", "nome": "Outro indicador", "unidade": "US$", "formato": "usd", "casas": 2}\n'
        "  ],\n"
        '  "dados": [\n'
        '    {"item": "Nome do Item 1", "grupo": "Grupo/Setor/Região (opcional)", "valores": {"indicador_1": 12.5, "indicador_2": 1500000000}},\n'
        '    {"item": "Nome do Item 2", "grupo": "Grupo/Setor/Região (opcional)", "valores": {"indicador_1": 8.2, "indicador_2": 980000000}}\n'
        "  ]\n"
        "}\n"
        "```\n"
        "3. Em 'formato', use apenas: 'num', 'pct', 'usd' ou 'brl'.\n"
        "4. Todos os valores em 'valores' devem ser NÚMEROS puros com ponto decimal (sem '%', 'R$', 'Bi', 'Tri'; se for em bilhões, converta para o valor numérico absoluto em unidades ou deixe explícito na unidade, ex: 'US$ Bi' com número em bilhões — mantendo a MESMA unidade para todos os itens). Se não houver dado confiável, use null.\n"
        "5. Garanta consistência de unidades entre todos os itens para que o gráfico fique comparável."
    )
    return prompt, {"chars": len(prompt)}


def _parse_tabela_textual_estudio(texto_raw: str) -> dict | None:
    """Converte tabela Markdown (| a | b |) ou CSV/TSV colado em dataset do Estúdio Livre."""
    linhas = [ln.strip() for ln in (texto_raw or "").splitlines() if ln.strip()]
    if len(linhas) < 2:
        return None

    rows: list[list[str]] = []
    if all("|" in ln for ln in linhas[:min(4, len(linhas))]):
        for ln in linhas:
            if re.match(r"^\|?[\s:\-|]+\|?$", ln):
                continue
            partes = [p.strip() for p in ln.strip("|").split("|")]
            if any(partes):
                rows.append(partes)
    else:
        amostra = "\n".join(linhas[:8])
        delim = "\t" if "\t" in amostra else (";" if amostra.count(";") >= amostra.count(",") else ",")
        try:
            reader = csv.reader(io.StringIO("\n".join(linhas)), delimiter=delim)
            rows = [[c.strip() for c in r] for r in reader if any(c.strip() for c in r)]
        except Exception:
            rows = []

    if len(rows) < 2 or len(rows[0]) < 2:
        return None

    headers = rows[0]
    n_cols = len(headers)
    body = [r + [""] * max(0, n_cols - len(r)) for r in rows[1:]]

    # Identifica colunas numéricas vs coluna de item/grupo
    col_nums: list[int] = []
    col_strs: list[int] = []
    for c_i in range(n_cols):
        vals_c = [r[c_i] for r in body]
        parsed_c = [_parse_num_m(v) for v in vals_c if str(v).strip() not in ("", "-", "—")]
        ok_cnt = sum(1 for v in parsed_c if v is not None)
        if parsed_c and ok_cnt >= max(1, int(len(parsed_c) * 0.6)):
            col_nums.append(c_i)
        else:
            col_strs.append(c_i)

    if not col_nums:
        return None

    idx_item = col_strs[0] if col_strs else 0
    idx_grp = col_strs[1] if len(col_strs) > 1 else None
    usadas: set[str] = set()
    indicadores = []
    mapa_ci_key: dict[int, str] = {}
    for c_i in col_nums:
        if c_i == idx_item:
            continue
        nome_c = headers[c_i] or f"Indicador {c_i}"
        ch = _slug_chave_estudio(nome_c, usadas)
        fmt_c, un_c, cas_c = _detectar_fmt_unidade(nome_c, [r[c_i] for r in body])
        mapa_ci_key[c_i] = ch
        indicadores.append({
            "chave": ch,
            "nome": nome_c,
            "unidade": un_c,
            "formato": fmt_c,
            "casas": cas_c,
            "cor": _PALETA_ESTUDIO[len(indicadores) % len(_PALETA_ESTUDIO)],
            "visivel": True,
            "formato_misto": "Barra",
            "eixo_y2": False,
        })

    if not indicadores:
        return None

    dados = []
    for r in body:
        it_nome = str(r[idx_item] or "").strip()
        if not it_nome:
            continue
        grp_nome = str(r[idx_grp] or "").strip() if idx_grp is not None else ""
        vals_d = {ch: _parse_num_m(r[c_i]) for c_i, ch in mapa_ci_key.items()}
        dados.append({"item": it_nome, "grupo": grp_nome, "valores": vals_d})

    if not dados:
        return None

    return {
        "titulo": "Gráfico Personalizado (Dados Importados)",
        "subtitulo": f"{len(dados)} itens · {len(indicadores)} indicadores",
        "eixo_label": headers[idx_item] or "Item",
        "indicadores": indicadores,
        "dados": dados,
    }


def parsear_dados_estudio_livre(texto_raw: str) -> tuple[dict | None, str]:
    """Aceita JSON estruturado, JSON em array plano, ou tabela CSV/TSV/Markdown."""
    if not texto_raw or not str(texto_raw).strip():
        return None, "Cole um JSON, CSV ou tabela Markdown antes de carregar."

    parsed = _extrair_json_ia(texto_raw)
    if parsed is None:
        tab = _parse_tabela_textual_estudio(texto_raw)
        if tab is not None:
            return tab, ""
        return None, "Não foi possível reconhecer JSON, CSV ou tabela Markdown válidos no texto colado."

    titulo = "Estúdio Livre de Gráficos"
    subtitulo = ""
    eixo_label = "Item"
    inds_raw: list[dict] = []
    rows_raw: list[dict] = []

    if isinstance(parsed, dict):
        titulo = str(parsed.get("titulo") or parsed.get("title") or titulo).strip()
        subtitulo = str(parsed.get("subtitulo") or parsed.get("subtitle") or parsed.get("fonte") or "").strip()
        eixo_label = str(parsed.get("eixo_label") or parsed.get("eixo") or parsed.get("categoria") or "Item").strip()
        if isinstance(parsed.get("indicadores"), list):
            inds_raw = [x for x in parsed["indicadores"] if isinstance(x, dict)]
        elif isinstance(parsed.get("indicators"), list):
            inds_raw = [x for x in parsed["indicators"] if isinstance(x, dict)]
        for k_d in ("dados", "data", "itens", "items", "rows"):
            if isinstance(parsed.get(k_d), list):
                rows_raw = [x for x in parsed[k_d] if isinstance(x, dict)]
                break
        if not rows_raw:
            rows_raw = _normalizar_lista_registros_ia(parsed)
    elif isinstance(parsed, list):
        rows_raw = [x for x in parsed if isinstance(x, dict)]

    if not rows_raw:
        return None, "O JSON foi lido, mas não contém registros em 'dados' (ou array de objetos)."

    usadas: set[str] = set()
    indicadores: list[dict] = []
    mapa_ind_ch: dict[str, dict] = {}

    for ind in inds_raw:
        nome_i = str(ind.get("nome") or ind.get("name") or ind.get("label") or ind.get("chave") or "").strip()
        ch_raw = str(ind.get("chave") or ind.get("key") or nome_i).strip()
        if not ch_raw:
            continue
        ch = _slug_chave_estudio(ch_raw, usadas) if ch_raw in usadas else ch_raw
        usadas.add(ch)
        fmt_i = str(ind.get("formato") or "num").strip().lower()
        if fmt_i not in ("num", "pct", "usd", "brl"):
            fmt_i = "num"
        un_i = str(ind.get("unidade") or ("%" if fmt_i == "pct" else ("US$" if fmt_i == "usd" else ("R$" if fmt_i == "brl" else "")))).strip()
        try:
            casas_i = int(ind.get("casas")) if ind.get("casas") is not None else (1 if fmt_i == "pct" else 2)
        except Exception:
            casas_i = 2
        meta_i = {
            "chave": ch,
            "nome": nome_i or ch,
            "unidade": un_i,
            "formato": fmt_i,
            "casas": casas_i,
            "cor": str(ind.get("cor") or _PALETA_ESTUDIO[len(indicadores) % len(_PALETA_ESTUDIO)]),
            "visivel": bool(ind.get("visivel", True)),
            "formato_misto": str(ind.get("formato_misto") or "Barra"),
            "eixo_y2": bool(ind.get("eixo_y2", False)),
            "_alias": ch_raw,
        }
        indicadores.append(meta_i)
        mapa_ind_ch[ch_raw] = meta_i
        mapa_ind_ch[ch] = meta_i

    dados: list[dict] = []
    chaves_item_cand = ("item", "nome", "name", "pais", "country", "ativo", "ticker", "categoria", "label", "titulo", "ano", "periodo")
    chaves_grp_cand = ("grupo", "group", "setor", "regiao", "region", "bloco", "classe", "tipo")

    # Caso não tenha metadados explícitos de indicadores, descobre a partir das chaves dos registros
    if not indicadores:
        todas_chaves: list[str] = []
        for r in rows_raw:
            src_v = r.get("valores") if isinstance(r.get("valores"), dict) else r
            for k in src_v.keys():
                if k not in todas_chaves:
                    todas_chaves.append(k)
        for k in todas_chaves:
            kl = k.lower().strip()
            if kl in chaves_item_cand or kl in chaves_grp_cand or kl in ("iso3", "iso", "ano_ref", "fonte"):
                continue
            vals_k = [
                (r.get("valores") if isinstance(r.get("valores"), dict) else r).get(k)
                for r in rows_raw
            ]
            if any(_parse_num_m(v) is not None for v in vals_k):
                ch = _slug_chave_estudio(k, usadas)
                fmt_i, un_i, cas_i = _detectar_fmt_unidade(k, vals_k)
                meta_i = {
                    "chave": ch,
                    "nome": k.replace("_", " ").strip().title() if "_" in k else k,
                    "unidade": un_i,
                    "formato": fmt_i,
                    "casas": cas_i,
                    "cor": _PALETA_ESTUDIO[len(indicadores) % len(_PALETA_ESTUDIO)],
                    "visivel": True,
                    "formato_misto": "Barra",
                    "eixo_y2": False,
                    "_alias": k,
                }
                indicadores.append(meta_i)
                mapa_ind_ch[k] = meta_i
                mapa_ind_ch[ch] = meta_i

    if not indicadores:
        return None, "Nenhum indicador numérico foi encontrado nos registros fornecidos."

    for idx_r, r in enumerate(rows_raw):
        item_val = None
        for kc in chaves_item_cand:
            for rk, rv in r.items():
                if rk.lower().strip() == kc and rv is not None and str(rv).strip():
                    item_val = str(rv).strip()
                    break
            if item_val:
                break
        if not item_val:
            for rk, rv in r.items():
                if isinstance(rv, str) and rv.strip() and rk not in ("grupo", "group", "fonte"):
                    item_val = rv.strip()
                    break
        if not item_val:
            item_val = f"Item {idx_r + 1}"

        grp_val = ""
        for kg in chaves_grp_cand:
            for rk, rv in r.items():
                if rk.lower().strip() == kg and rv is not None and str(rv).strip():
                    grp_val = str(rv).strip()
                    break
            if grp_val:
                break

        src_vals = r.get("valores") if isinstance(r.get("valores"), dict) else r
        vals_row: dict[str, float | None] = {}
        for ind in indicadores:
            ch = ind["chave"]
            al = ind.get("_alias", ch)
            raw_v = src_vals.get(ch) if ch in src_vals else src_vals.get(al)
            vals_row[ch] = _parse_num_m(raw_v)
        dados.append({"item": item_val, "grupo": grp_val, "valores": vals_row})

    for ind in indicadores:
        ind.pop("_alias", None)

    return {
        "titulo": titulo,
        "subtitulo": subtitulo or f"{len(dados)} itens · {len(indicadores)} indicadores",
        "eixo_label": eixo_label,
        "indicadores": indicadores,
        "dados": dados,
    }, ""


def extrair_dataset_macro_para_estudio(
    itens_mg: list[dict],
    cols_k: list[str],
    em_brl: bool = False,
    usd_brl: float = 5.75,
    brl_ytd: float = 0.0,
) -> dict:
    """Converte países e colunas selecionadas do Macro Global em um dataset editável do Estúdio Livre."""
    mapa_meta = {c["k"]: c for c in COLUNAS_MACRO}
    inds: list[dict] = []
    for idx_k, k in enumerate(cols_k):
        if k not in mapa_meta or k in ("pais", "regime"):
            continue
        lbl = mapa_meta[k]["lbl"].replace("<br>", " ")
        if em_brl and k == "pib_total":
            lbl = "PIB Total (R$)"
        elif em_brl and k == "pib_pc":
            lbl = "PIB per Capita (R$)"
        elif em_brl and k == "cambio_ytd":
            lbl = "Câmbio YTD vs BRL"
        fam = _familia_unidade_macro(k)
        if fam in ("usd_total", "usd_pc"):
            fmt_k = "brl" if em_brl else "usd"
            un_k = "R$" if em_brl else "US$"
            cas_k = 0 if fam == "usd_pc" else 2
        elif fam == "bps":
            fmt_k, un_k, cas_k = "num", "bps", 0
        elif fam == "ratio":
            fmt_k, un_k, cas_k = "num", "x", 2
        elif fam == "rating":
            fmt_k, un_k, cas_k = "num", "pts", 1
        else:
            fmt_k, un_k, cas_k = "pct", "%", 1
        inds.append({
            "chave": k,
            "nome": lbl,
            "unidade": un_k,
            "formato": fmt_k,
            "casas": cas_k,
            "cor": _PALETA_ESTUDIO[idx_k % len(_PALETA_ESTUDIO)],
            "visivel": True,
            "formato_misto": "Linha" if k in ("juros", "juro_real", "inflacao", "desemprego", "dif_rg", "cds_5y", "rating") else "Barra",
            "eixo_y2": False,
        })

    dados: list[dict] = []
    for it in itens_mg:
        vals_row: dict[str, float | None] = {}
        for ind in inds:
            v, _ = _valor_indicador_macro(it, ind["chave"], em_brl, usd_brl, brl_ytd)
            vals_row[ind["chave"]] = v
        dados.append({
            "item": it["nome_pt"],
            "grupo": _continente_grafico(it),
            "valores": vals_row,
        })

    return {
        "titulo": "Análise Macro Global (Estúdio Livre)",
        "subtitulo": f"{len(dados)} países importados do Macro Global",
        "eixo_label": "País",
        "indicadores": inds,
        "dados": dados,
    }


def avaliar_formula_estudio(dataset: dict, expressao: str) -> tuple[list[float | None], str]:
    """Avalia de forma segura (via AST) uma fórmula matemática usando chaves dos indicadores."""
    expr = (expressao or "").strip()
    if not expr:
        return [], "Digite uma fórmula matemática."
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        return [], f"Erro de sintaxe na fórmula: {exc.msg}"

    funcs = {"abs": abs, "min": min, "max": max, "round": round, "sqrt": math.sqrt}
    ops_bin = {
        ast.Add: lambda a, b: a + b,
        ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: (a / b) if abs(b) > 1e-12 else None,
        ast.Pow: lambda a, b: (a ** b) if abs(b) <= 12 else None,
        ast.Mod: lambda a, b: (a % b) if abs(b) > 1e-12 else None,
    }

    def _eval_node(node, env: dict[str, float | None]) -> float | None:
        if isinstance(node, ast.Expression):
            return _eval_node(node.body, env)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)):
                return float(node.value)
            raise ValueError("Apenas números são permitidos.")
        if isinstance(node, ast.Name):
            if node.id not in env:
                raise ValueError(f"Indicador desconhecido: '{node.id}'")
            return env[node.id]
        if isinstance(node, ast.UnaryOp):
            v = _eval_node(node.operand, env)
            if v is None:
                return None
            if isinstance(node.op, ast.USub):
                return -v
            if isinstance(node.op, ast.UAdd):
                return +v
            raise ValueError("Operador unário não suportado.")
        if isinstance(node, ast.BinOp):
            if type(node.op) not in ops_bin:
                raise ValueError("Operação não suportada.")
            a = _eval_node(node.left, env)
            b = _eval_node(node.right, env)
            if a is None or b is None:
                return None
            res = ops_bin[type(node.op)](a, b)
            return res if (res is not None and math.isfinite(res)) else None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in funcs:
            args = [_eval_node(a, env) for a in node.args]
            if any(a is None for a in args):
                return None
            res = float(funcs[node.func.id](*args))
            return res if math.isfinite(res) else None
        raise ValueError("Expressão não permitida. Use +, -, *, /, **, parênteses e nomes dos indicadores.")

    chaves = [ind["chave"] for ind in (dataset.get("indicadores") or [])]
    resultados: list[float | None] = []
    for row in (dataset.get("dados") or []):
        vals = row.get("valores") or {}
        env = {k: (_parse_num_m(vals.get(k))) for k in chaves}
        try:
            resultados.append(_eval_node(tree, env))
        except ValueError as exc:
            return [], str(exc)
        except Exception:
            resultados.append(None)
    return resultados, ""


def criar_fig_estudio_livre(dataset: dict, cfg: dict) -> go.Figure:
    """Construtor universal de gráficos para o Estúdio Livre (10 tipos, transformações, filtros e eixos)."""
    inds_all = [ind for ind in (dataset.get("indicadores") or []) if ind.get("visivel", True)]
    rows_all = list(dataset.get("dados") or [])

    def _fig_msg(msg: str) -> go.Figure:
        f = go.Figure()
        f.update_layout(
            paper_bgcolor="rgba(5,12,28,0.88)",
            plot_bgcolor="rgba(8,16,36,0.85)",
            height=260,
            annotations=[dict(text=msg, showarrow=False, font=dict(color="#94a3b8", size=13))],
        )
        return f

    if not rows_all or not inds_all:
        return _fig_msg("Carregue ou adicione dados e marque pelo menos 1 indicador visível para montar o gráfico.")

    grupos_sel = set(cfg.get("grupos_sel") or [])
    itens_sel = set(cfg.get("itens_sel") or [])
    rows_f = [
        r for r in rows_all
        if (not grupos_sel or (r.get("grupo") or "Sem grupo") in grupos_sel)
        and (not itens_sel or r.get("item") in itens_sel)
    ]
    if not rows_f:
        return _fig_msg("Nenhum item corresponde aos filtros atuais.")

    tipo = str(cfg.get("tipo") or "Barras Verticais")
    escala_modo = str(cfg.get("escala") or "Auto (Painéis por escala)")
    ord_modo = str(cfg.get("ordenacao") or "Maior primeiro")
    ord_ind = str(cfg.get("ord_ind") or inds_all[0]["chave"])
    if ord_ind not in {i["chave"] for i in inds_all}:
        ord_ind = inds_all[0]["chave"]
    transf = str(cfg.get("transformacao") or "Original")
    ref_item_nome = str(cfg.get("ref_item") or "")
    usar_log = bool(cfg.get("usar_log", False))
    mostrar_valores = bool(cfg.get("mostrar_valores", True))
    mostrar_legenda = bool(cfg.get("mostrar_legenda", True))
    altura_custom = int(cfg.get("altura") or 0)
    top_n = cfg.get("top_n")
    linha_ref_modo = str(cfg.get("linha_ref_modo") or "Nenhuma")
    linha_ref_val = cfg.get("linha_ref_val")

    titulo = str(cfg.get("titulo") or dataset.get("titulo") or "Estúdio Livre de Gráficos")
    subtitulo = str(cfg.get("subtitulo") or dataset.get("subtitulo") or "")

    # Calcula valores após transformação matemática
    mapa_ind = {i["chave"]: i for i in inds_all}
    val_trans: dict[str, list[float | None]] = {}
    fmt_eff: dict[str, tuple[str, str, int]] = {}
    for ind in inds_all:
        ch = ind["chave"]
        orig = [_parse_num_m((r.get("valores") or {}).get(ch)) for r in rows_f]
        validos = [v for v in orig if v is not None and math.isfinite(v)]
        if transf == "% do Total (Participação)":
            soma_abs = sum(abs(v) for v in validos)
            val_trans[ch] = [((v / soma_abs) * 100.0 if (v is not None and soma_abs > 0) else None) for v in orig]
            fmt_eff[ch] = ("pct", "%", 1)
        elif transf == "Índice Base 100 (vs 1º item)":
            base_v = next((v for v in orig if v is not None and abs(v) > 1e-12), None)
            val_trans[ch] = [((v / base_v) * 100.0 if (v is not None and base_v is not None) else None) for v in orig]
            fmt_eff[ch] = ("num", "pts", 1)
        elif transf == "Diferença vs Média":
            med_v = (sum(validos) / len(validos)) if validos else None
            val_trans[ch] = [((v - med_v) if (v is not None and med_v is not None) else None) for v in orig]
            fmt_eff[ch] = (ind.get("formato", "num"), ind.get("unidade", ""), ind.get("casas", 2))
        elif transf == "Diferença vs Referência":
            idx_rf = next((idx for idx, r in enumerate(rows_f) if r.get("item") == ref_item_nome), 0)
            v_rf = orig[idx_rf] if idx_rf < len(orig) else None
            val_trans[ch] = [((v - v_rf) if (v is not None and v_rf is not None) else None) for v in orig]
            fmt_eff[ch] = (ind.get("formato", "num"), ind.get("unidade", ""), ind.get("casas", 2))
        else:
            val_trans[ch] = orig
            fmt_eff[ch] = (ind.get("formato", "num"), ind.get("unidade", ""), ind.get("casas", 2))

    # Ordenação dos índices de rows_f
    indices = list(range(len(rows_f)))
    if ord_modo == "Alfabética":
        indices.sort(key=lambda idx: str(rows_f[idx].get("item") or "").lower())
    elif ord_modo in ("Maior primeiro", "Menor primeiro"):
        rev = (ord_modo == "Maior primeiro")
        vals_ord = val_trans.get(ord_ind, [None] * len(rows_f))
        indices.sort(key=lambda idx: (vals_ord[idx] is None, -(vals_ord[idx] or 0.0) if rev else (vals_ord[idx] or 0.0)))

    if isinstance(top_n, int) and top_n > 0:
        indices = indices[:top_n]

    rows_p = [rows_f[i] for i in indices]
    val_p = {ch: [vals[i] for i in indices] for ch, vals in val_trans.items()}
    itens_nomes = [str(r.get("item") or "") for r in rows_p]
    grupos_nomes = [str(r.get("grupo") or "Geral") for r in rows_p]

    suf_transf = f" · {transf}" if transf != "Original" else ""
    tit_html = f"<b>{titulo}</b>" + (f"<br><span style='font-size:11.5px;color:#94a3b8;'>{subtitulo}{suf_transf}</span>" if (subtitulo or suf_transf) else "")

    # 1) DISPERSÃO / BOLHAS
    if tipo in ("Dispersão (X vs Y)", "Bolhas (X, Y, Tamanho)"):
        kx = str(cfg.get("ind_x") or inds_all[0]["chave"])
        ky = str(cfg.get("ind_y") or (inds_all[1]["chave"] if len(inds_all) > 1 else inds_all[0]["chave"]))
        kt = str(cfg.get("ind_tam") or "") if tipo == "Bolhas (X, Y, Tamanho)" else ""
        if kx not in val_p:
            kx = inds_all[0]["chave"]
        if ky not in val_p:
            ky = inds_all[min(1, len(inds_all) - 1)]["chave"]
        if kt and kt not in val_p:
            kt = ""

        pts = []
        for idx_r, r in enumerate(rows_p):
            vx = val_p[kx][idx_r]
            vy = val_p[ky][idx_r]
            if vx is None or vy is None:
                continue
            vt = val_p[kt][idx_r] if kt else None
            tx = _fmt_valor_estudio(vx, *fmt_eff[kx])
            ty = _fmt_valor_estudio(vy, *fmt_eff[ky])
            tt = _fmt_valor_estudio(vt, *fmt_eff[kt]) if (kt and vt is not None) else ""
            pts.append({
                "item": r["item"],
                "grupo": r.get("grupo") or "Itens",
                "x": vx, "y": vy, "vt": vt, "sz": 13.0,
                "hover": f"<b>{r['item']}</b>" + (f" ({r['grupo']})" if r.get("grupo") else "")
                         + f"<br>{mapa_ind[kx]['nome']}: <b>{tx}</b><br>{mapa_ind[ky]['nome']}: <b>{ty}</b>"
                         + (f"<br>{mapa_ind[kt]['nome']}: <b>{tt}</b>" if (kt and vt is not None) else ""),
            })
        if not pts:
            return _fig_msg("Sem pontos válidos para os eixos X e Y selecionados.")

        if kt:
            vts = [abs(p["vt"]) for p in pts if p["vt"] is not None]
            if vts and max(vts) > min(vts):
                use_log_s = (min(vts) > 0 and (max(vts) / min(vts)) > 20.0)
                t_vals = [math.log10(v) if use_log_s else v for v in vts]
                mn_t, mx_t = min(t_vals), max(t_vals)
                for p in pts:
                    if p["vt"] is not None:
                        tv = math.log10(abs(p["vt"])) if use_log_s else abs(p["vt"])
                        p["sz"] = 10.0 + 26.0 * ((tv - mn_t) / max(1e-9, mx_t - mn_t))

        log_x = bool(usar_log and all(p["x"] > 0 for p in pts))
        log_y = bool(usar_log and all(p["y"] > 0 for p in pts))
        fig = go.Figure()
        grupos_ord = list(dict.fromkeys(p["grupo"] for p in pts))
        for g_idx, grp in enumerate(grupos_ord):
            sub = [p for p in pts if p["grupo"] == grp]
            cor_g = _PALETA_ESTUDIO[g_idx % len(_PALETA_ESTUDIO)]
            fig.add_trace(
                go.Scatter(
                    x=[p["x"] for p in sub],
                    y=[p["y"] for p in sub],
                    mode="markers+text" if (mostrar_valores and len(pts) <= 45) else "markers",
                    name=grp,
                    marker=dict(size=[p["sz"] for p in sub], color=cor_g, opacity=0.88, line=dict(color="rgba(255,255,255,0.75)", width=1)),
                    text=[p["item"] for p in sub],
                    textposition="top center",
                    textfont=dict(size=10.5, color="#f1f5f9"),
                    customdata=[p["hover"] for p in sub],
                    hovertemplate="%{customdata}<extra></extra>",
                )
            )
        fig.update_layout(
            title=dict(text=tit_html, x=0.01, y=0.96, font=dict(size=14, color="#f8fafc")),
            margin=dict(l=58, r=24, t=72, b=52),
            paper_bgcolor="rgba(5,12,28,0.88)",
            plot_bgcolor="rgba(8,16,36,0.85)",
            height=altura_custom or 470,
            showlegend=mostrar_legenda and len(grupos_ord) > 1,
            separators=",.",
            xaxis=dict(title=mapa_ind[kx]["nome"] + (" (log)" if log_x else ""), type="log" if log_x else "linear", showgrid=True, gridcolor="rgba(148,163,184,0.16)", griddash="dot", zeroline=not log_x, zerolinecolor="rgba(255,255,255,0.28)", color="#cbd5e1"),
            yaxis=dict(title=mapa_ind[ky]["nome"] + (" (log)" if log_y else ""), type="log" if log_y else "linear", showgrid=True, gridcolor="rgba(148,163,184,0.16)", griddash="dot", zeroline=not log_y, zerolinecolor="rgba(255,255,255,0.28)", color="#cbd5e1"),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1, font=dict(size=11, color="#e2e8f0")),
        )
        return fig

    # 2) PIZZA / ROSCA
    if tipo == "Pizza / Rosca":
        ind_p = mapa_ind.get(ord_ind, inds_all[0])
        ch_p = ind_p["chave"]
        pares = [(it, abs(v), v) for it, v in zip(itens_nomes, val_p[ch_p]) if v is not None and abs(v) > 0]
        if not pares:
            return _fig_msg(f"Sem valores positivos/não-nulos para '{ind_p['nome']}' no gráfico de Pizza / Rosca.")
        fig = go.Figure(
            go.Pie(
                labels=[p[0] for p in pares],
                values=[p[1] for p in pares],
                hole=0.42,
                textinfo="label+percent" if mostrar_valores else "none",
                textfont=dict(size=11.5, color="#f8fafc"),
                marker=dict(colors=[_PALETA_ESTUDIO[i % len(_PALETA_ESTUDIO)] for i in range(len(pares))], line=dict(color="#0b1326", width=1.5)),
                customdata=[_fmt_valor_estudio(p[2], *fmt_eff[ch_p]) for p in pares],
                hovertemplate=f"<b>%{{label}}</b><br>{ind_p['nome']}: <b>%{{customdata}}</b> (%{{percent}})<extra></extra>",
            )
        )
        fig.update_layout(
            title=dict(text=tit_html, x=0.01, y=0.96, font=dict(size=14, color="#f8fafc")),
            margin=dict(l=24, r=24, t=74, b=28),
            paper_bgcolor="rgba(5,12,28,0.88)",
            height=altura_custom or 450,
            showlegend=mostrar_legenda,
            legend=dict(font=dict(size=11, color="#e2e8f0")),
        )
        return fig

    # 3) RADAR / TEIA
    if tipo == "Radar / Teia":
        if len(inds_all) < 2:
            return _fig_msg("Selecione pelo menos 2 indicadores para montar o gráfico Radar / Teia.")
        theta = [ind["nome"] for ind in inds_all]
        # Normaliza cada eixo (0..100) se estiverem em escalas muito diferentes ou se Normalizado estiver ativo
        norm_eixos: dict[str, list[float]] = {}
        for ind in inds_all:
            ch = ind["chave"]
            vs = [v for v in val_p[ch] if v is not None]
            mn_v, mx_v = (min(vs), max(vs)) if vs else (0.0, 1.0)
            if mx_v > mn_v:
                norm_eixos[ch] = [((v - mn_v) / (mx_v - mn_v) * 100.0) if v is not None else 0.0 for v in val_p[ch]]
            else:
                norm_eixos[ch] = [50.0 if v is not None else 0.0 for v in val_p[ch]]

        fig = go.Figure()
        for idx_r, it_nome in enumerate(itens_nomes[:12]):
            r_vals = [norm_eixos[ind["chave"]][idx_r] for ind in inds_all]
            orig_txts = [_fmt_valor_estudio(val_p[ind["chave"]][idx_r], *fmt_eff[ind["chave"]]) for ind in inds_all]
            cor_r = _PALETA_ESTUDIO[idx_r % len(_PALETA_ESTUDIO)]
            fig.add_trace(
                go.Scatterpolar(
                    r=r_vals + [r_vals[0]],
                    theta=theta + [theta[0]],
                    fill="toself",
                    opacity=0.45,
                    name=it_nome,
                    line=dict(color=cor_r, width=2.2),
                    customdata=orig_txts + [orig_txts[0]],
                    hovertemplate=f"<b>{it_nome}</b><br>%{{theta}}: <b>%{{customdata}}</b> (índice %{{r:.0f}}/100)<extra></extra>",
                )
            )
        fig.update_layout(
            title=dict(text=tit_html, x=0.01, y=0.96, font=dict(size=14, color="#f8fafc")),
            margin=dict(l=48, r=48, t=84, b=36),
            paper_bgcolor="rgba(5,12,28,0.88)",
            height=altura_custom or 460,
            showlegend=mostrar_legenda,
            polar=dict(
                bgcolor="rgba(8,16,36,0.85)",
                radialaxis=dict(visible=True, range=[0, 105], gridcolor="rgba(148,163,184,0.22)", tickfont=dict(size=9.5, color="#94a3b8")),
                angularaxis=dict(gridcolor="rgba(148,163,184,0.22)", tickfont=dict(size=11, color="#e2e8f0")),
            ),
            legend=dict(orientation="h", yanchor="bottom", y=1.06, xanchor="right", x=1, font=dict(size=11, color="#e2e8f0")),
        )
        return fig

    # 4) MAPA DE CALOR
    if tipo == "Mapa de Calor":
        z_mat, txt_mat = [], []
        for ind in inds_all:
            ch = ind["chave"]
            vs = val_p[ch]
            validos = [v for v in vs if v is not None]
            txt_mat.append([_fmt_valor_estudio(v, *fmt_eff[ch]) for v in vs])
            if validos and max(validos) > min(validos):
                mn, mx = min(validos), max(validos)
                if usar_log and mn > 0:
                    l_mn, l_mx = math.log10(mn), math.log10(mx)
                    z_mat.append([((math.log10(v) - l_mn) / (l_mx - l_mn)) if v is not None else None for v in vs])
                else:
                    z_mat.append([((v - mn) / (mx - mn)) if v is not None else None for v in vs])
            else:
                z_mat.append([0.5 if v is not None else None for v in vs])
        fig = go.Figure(
            go.Heatmap(
                z=z_mat,
                x=itens_nomes,
                y=[ind["nome"] for ind in inds_all],
                text=txt_mat,
                texttemplate="%{text}" if mostrar_valores else None,
                textfont=dict(size=11.5 if len(itens_nomes) <= 14 else 10, color="#f8fafc"),
                xgap=2,
                ygap=2,
                colorscale=[[0.0, "#1e3a8a"], [0.5, "#0284c7"], [1.0, "#ef4444"]],
                showscale=False,
                hovertemplate="<b>%{x}</b><br>%{y}: <b>%{text}</b><extra></extra>",
            )
        )
        fig.update_layout(
            title=dict(text=tit_html, x=0.01, y=0.96, font=dict(size=14, color="#f8fafc")),
            margin=dict(l=175, r=24, t=72, b=72),
            paper_bgcolor="rgba(5,12,28,0.88)",
            plot_bgcolor="rgba(8,16,36,0.85)",
            height=altura_custom or max(360, len(inds_all) * 52 + 140),
            xaxis=dict(tickfont=dict(size=11.5, color="#e2e8f0"), tickangle=-22),
            yaxis=dict(tickfont=dict(size=11.5, color="#e2e8f0"), autorange="reversed"),
        )
        return fig

    # 5) CASCATA / RANKING (+/-) E GRÁFICOS CARTESIANOS (BARRAS, LINHAS, ÁREA, MISTO)
    eh_horiz = (tipo in ("Barras Horizontais", "Cascata / Ranking (+/-)"))
    if eh_horiz:
        rows_p = list(reversed(rows_p))
        itens_nomes = list(reversed(itens_nomes))
        val_p = {ch: list(reversed(vs)) for ch, vs in val_p.items()}

    inds_keys = [i["chave"] for i in inds_all]
    series_info: dict[str, dict] = {}
    for ind in inds_all:
        ch = ind["chave"]
        vs = val_p[ch]
        v_val = [v for v in vs if v is not None and math.isfinite(v)]
        mn = min(v_val) if v_val else 0.0
        mx = max(v_val) if v_val else 0.0
        fmt_i, un_i, cas_i = fmt_eff[ch]
        series_info[ch] = {
            "vals": vs,
            "vals_validos": v_val,
            "txts_full": [_fmt_valor_estudio(v, fmt_i, un_i, cas_i) for v in vs],
            "txts_curto": [_fmt_curto_estudio(v, fmt_i, un_i, min(cas_i, 1)) for v in vs],
            "ref": max(abs(mn), abs(mx), mx - mn, 1e-9),
            "has_neg": (mn < 0),
            "fam": f"{fmt_i}:{un_i}",
        }

    def _fmt_traco(ind: dict) -> str:
        if tipo == "Linhas":
            return "Linha"
        if tipo == "Área":
            return "Área"
        if eh_horiz or tipo == "Barras Verticais":
            return "Barra"
        return str(ind.get("formato_misto") or "Barra")

    fmt_por_k = {i["chave"]: _fmt_traco(i) for i in inds_all}
    eh_normalizado = (escala_modo == "Normalizado (0–100%)")
    eh_duplo = (escala_modo == "Eixo duplo (Y1 + Y2)" and len(inds_keys) >= 2 and not eh_horiz)

    if eh_duplo:
        y2_keys = [i["chave"] for i in inds_all if i.get("eixo_y2")]
        if not y2_keys:
            y2_keys = [i["chave"] for i in inds_all if fmt_por_k[i["chave"]] != "Barra"]
        if not y2_keys or len(y2_keys) == len(inds_keys):
            y2_keys = [inds_keys[-1]]
        y2_set = set(y2_keys)
        grupos = [inds_keys]
    else:
        y2_set = set()
        grupos = _agrupar_indicadores_por_escala(inds_keys, series_info, escala_modo)

    n_paineis = len(grupos)
    eh_grade = (escala_modo == "Grade 2 colunas (1 por indicador)" and n_paineis >= 2 and not eh_duplo)
    n_cols = 2 if eh_grade else 1
    n_rows = math.ceil(n_paineis / 2) if eh_grade else n_paineis

    titulos_paineis = [
        " · ".join(mapa_ind[k]["nome"] for k in g)
        for g in grupos
    ] if n_paineis > 1 else None

    if eh_duplo:
        fig = make_subplots(rows=1, cols=1, specs=[[{"secondary_y": True}]])
    elif n_paineis > 1:
        v_sp = min(0.11 if not eh_grade else 0.14, 0.28 / max(1, n_rows - 1))
        fig = make_subplots(
            rows=n_rows, cols=n_cols,
            shared_xaxes=(not eh_horiz and not eh_grade),
            horizontal_spacing=0.11 if eh_horiz else 0.08,
            vertical_spacing=v_sp,
            subplot_titles=titulos_paineis,
        )
    else:
        fig = make_subplots(rows=1, cols=1)

    for p_idx, g in enumerate(grupos):
        r_pos = ((p_idx // 2) + 1) if eh_grade else (p_idx + 1)
        c_pos = ((p_idx % 2) + 1) if eh_grade else 1
        n_bars = len(itens_nomes) * max(1, sum(1 for k in g if fmt_por_k[k] == "Barra"))
        pos_txt = "none" if not mostrar_valores else ("outside" if n_bars <= 36 else ("auto" if n_bars <= 64 else "none"))

        for k in g:
            ind = mapa_ind[k]
            st_k = series_info[k]
            vals_orig = st_k["vals"]
            fmt_k = fmt_por_k[k]
            is_sec = (k in y2_set)
            cor_i = str(ind.get("cor") or _PALETA_ESTUDIO[inds_keys.index(k) % len(_PALETA_ESTUDIO)])

            if eh_normalizado and not eh_duplo:
                vv = st_k["vals_validos"]
                mn_k, mx_k = (min(vv), max(vv)) if vv else (0.0, 1.0)
                if vv and mx_k > mn_k:
                    vals_plot = [(8.0 + 92.0 * (v - mn_k) / (mx_k - mn_k)) if v is not None else None for v in vals_orig]
                else:
                    vals_plot = [(50.0 if v is not None else None) for v in vals_orig]
                hv_extra = [f"{tf} (índice {vp:.0f}/100)" if (v is not None and vp is not None) else "—" for v, vp, tf in zip(vals_orig, vals_plot, st_k["txts_full"])]
            else:
                vals_plot = vals_orig
                hv_extra = st_k["txts_full"]

            if tipo == "Cascata / Ranking (+/-)" or (len(inds_keys) == 1 and any((v is not None and v < 0) for v in vals_orig)):
                cor_bar = [("#ef4444" if (v is not None and v < 0) else "#22c55e") for v in vals_orig]
            else:
                cor_bar = cor_i

            add_kw = {"row": r_pos, "col": c_pos}
            if eh_duplo:
                add_kw["secondary_y"] = is_sec

            if fmt_k in ("Linha", "Área"):
                eh_area = (fmt_k == "Área")
                fig.add_trace(
                    go.Scatter(
                        x=itens_nomes,
                        y=vals_plot,
                        mode="lines+markers+text" if (mostrar_valores and len(itens_nomes) <= 20) else "lines+markers",
                        name=ind["nome"] + (" (Y2)" if (eh_duplo and is_sec) else ""),
                        line=dict(color=cor_i, width=2.6),
                        marker=dict(size=7.5, color=cor_i, line=dict(color="#e0f2fe", width=1)),
                        fill="tozeroy" if eh_area else None,
                        fillcolor=_hex_to_rgba_macro(cor_i, 0.22) if eh_area else None,
                        text=st_k["txts_curto"] if mostrar_valores else None,
                        textposition="top center",
                        textfont=dict(size=10.5, color="#e2e8f0"),
                        customdata=hv_extra,
                        hovertemplate=f"<b>%{{x}}</b><br>{ind['nome']}: <b>%{{customdata}}</b><extra></extra>",
                    ),
                    **add_kw,
                )
            else:
                fig.add_trace(
                    go.Bar(
                        x=vals_plot if eh_horiz else itens_nomes,
                        y=itens_nomes if eh_horiz else vals_plot,
                        orientation="h" if eh_horiz else "v",
                        name=ind["nome"] + (" (Y2)" if (eh_duplo and is_sec) else ""),
                        marker=dict(color=cor_bar, opacity=0.93),
                        text=st_k["txts_curto"] if pos_txt != "none" else None,
                        textposition=pos_txt,
                        cliponaxis=False,
                        textfont=dict(size=10.5 if len(itens_nomes) > 8 else 11.5, color="#e2e8f0"),
                        customdata=hv_extra,
                        hovertemplate=f"<b>%{{{'y' if eh_horiz else 'x'}}}</b><br>{ind['nome']}: <b>%{{customdata}}</b><extra></extra>",
                    ),
                    **add_kw,
                )

        # Configura eixos do painel
        y1_keys = [k for k in g if k not in y2_set] or g
        vals_y1 = [v for k in y1_keys for v in series_info[k]["vals_validos"]]
        y1_log = bool((not eh_normalizado) and usar_log and vals_y1 and min(vals_y1) > 0)
        y1_kw = dict(
            type="log" if y1_log else "linear",
            showgrid=True, gridcolor="rgba(148,163,184,0.16)", griddash="dot",
            showline=True, linecolor="rgba(148,163,184,0.32)",
            zeroline=(not y1_log), zerolinecolor="rgba(255,255,255,0.38)",
            color="#cbd5e1", tickfont=dict(size=11, color="#cbd5e1"),
        )
        if eh_normalizado and not eh_duplo:
            y1_kw["range"] = [0, 115]
            y1_kw["title"] = dict(text="Escala 0–100%", font=dict(size=11, color="#94a3b8"))

        if eh_duplo:
            vals_y2 = [v for k in y2_set for v in series_info[k]["vals_validos"]]
            y2_log = bool(usar_log and vals_y2 and min(vals_y2) > 0)
            y1_kw["title"] = dict(text=" · ".join(mapa_ind[k]["nome"] for k in y1_keys[:2]), font=dict(size=11, color="#cbd5e1"))
            y2_kw = dict(
                type="log" if y2_log else "linear",
                showgrid=False, showline=True, linecolor="rgba(148,163,184,0.32)",
                color="#93c5fd", tickfont=dict(size=11, color="#93c5fd"),
                title=dict(text=" · ".join(mapa_ind[k]["nome"] for k in y2_set), font=dict(size=11, color="#93c5fd")),
            )
            fig.update_yaxes(**y1_kw, automargin=True, row=1, col=1, secondary_y=False)
            fig.update_yaxes(**y2_kw, automargin=True, row=1, col=1, secondary_y=True)
            fig.update_xaxes(showgrid=True, gridcolor="rgba(148,163,184,0.14)", griddash="dot", color="#e2e8f0", tickangle=-24 if len(itens_nomes) > 8 else 0, row=1, col=1)
        elif eh_horiz:
            fig.update_xaxes(**y1_kw, row=r_pos, col=c_pos)
            fig.update_yaxes(showgrid=False, color="#e2e8f0", tickfont=dict(size=11.5, color="#e2e8f0"), automargin=True, row=r_pos, col=c_pos)
        else:
            fig.update_yaxes(**y1_kw, automargin=True, row=r_pos, col=c_pos)
            fig.update_xaxes(showgrid=True, gridcolor="rgba(148,163,184,0.14)", griddash="dot", color="#e2e8f0", tickangle=-24 if (len(itens_nomes) > 8 or eh_grade) else 0, row=r_pos, col=c_pos)

    # Linha de referência opcional (em painel único cartesiano)
    if n_paineis == 1 and not eh_normalizado and linha_ref_modo != "Nenhuma":
        ref_v_plot = None
        ref_lbl_txt = ""
        k_ref_l = ord_ind if ord_ind in series_info else inds_keys[0]
        vs_ref = sorted(series_info[k_ref_l]["vals_validos"])
        if linha_ref_modo == "Média" and vs_ref:
            ref_v_plot = sum(vs_ref) / len(vs_ref)
            ref_lbl_txt = f"Média ({_fmt_valor_estudio(ref_v_plot, *fmt_eff[k_ref_l])})"
        elif linha_ref_modo == "Mediana" and vs_ref:
            m_i = len(vs_ref) // 2
            ref_v_plot = vs_ref[m_i] if len(vs_ref) % 2 == 1 else (vs_ref[m_i - 1] + vs_ref[m_i]) / 2.0
            ref_lbl_txt = f"Mediana ({_fmt_valor_estudio(ref_v_plot, *fmt_eff[k_ref_l])})"
        elif linha_ref_modo == "Valor manual" and linha_ref_val is not None:
            ref_v_plot = float(linha_ref_val)
            ref_lbl_txt = f"Alvo ({_fmt_valor_estudio(ref_v_plot, *fmt_eff[k_ref_l])})"
        if ref_v_plot is not None and math.isfinite(ref_v_plot):
            if eh_horiz:
                fig.add_vline(x=ref_v_plot, line_dash="dash", line_color="#fbbf24", line_width=1.6, annotation_text=ref_lbl_txt, annotation_font_color="#fbbf24")
            else:
                fig.add_hline(y=ref_v_plot, line_dash="dash", line_color="#fbbf24", line_width=1.6, annotation_text=ref_lbl_txt, annotation_font_color="#fbbf24")

    if altura_custom > 0:
        alt_calc = altura_custom
    elif eh_horiz:
        alt_calc = min(1900, max(380, len(itens_nomes) * 28 + 140)) if n_paineis == 1 else min(2000, n_rows * max(250, len(itens_nomes) * 26 + 70) + 120)
    else:
        alt_calc = 470 if n_rows == 1 else (660 if n_rows == 2 else min(1750, n_rows * 295 + 125))

    fig.update_layout(
        title=dict(text=tit_html, x=0.01, y=0.985 if n_paineis > 1 else 0.97, font=dict(size=14, color="#f8fafc")),
        margin=dict(l=145 if eh_horiz else 64, r=64 if eh_duplo else 28, t=108 if n_paineis > 1 else 80, b=66 if not eh_horiz else 44),
        paper_bgcolor="rgba(5,12,28,0.88)",
        plot_bgcolor="rgba(8,16,36,0.85)",
        height=alt_calc,
        barmode="group",
        bargap=0.22,
        bargroupgap=0.08,
        showlegend=mostrar_legenda and (len(inds_keys) > 1 or n_paineis > 1),
        separators=",.",
        legend=dict(orientation="h", yanchor="bottom", y=1.02 if n_paineis == 1 else 1.055, xanchor="right", x=1, font=dict(size=11, color="#e2e8f0")),
    )
    for ann in (fig.layout.annotations or []):
        if ann.text in (titulos_paineis or []):
            ann.update(font=dict(size=12, color="#f1f5f9"), yshift=2)
    return fig