"""Motor de dados macroeconomicos e fiscais globais (~195 paises) com carga sob demanda."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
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
import requests

from modules.data_fetcher import HEADERS, _get_http_session

ANO_ALVO_MACRO = 2026
TTL_MACRO_MEM = 6 * 3600
TTL_MACRO_DISK = 12 * 3600
_ARQ_CACHE_MACRO = os.path.join(tempfile.gettempdir(), "painel_b3_macro_global_v1.json")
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