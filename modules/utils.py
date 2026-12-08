import math
import unicodedata


def _norm_txt(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()


def fmt_num(val: float, casas: int = 2) -> str:
    s = f"{val:,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_bi_mi(val: float | None) -> str:
    if val is None:
        return "—"
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(fv):
        return "—"
    sinal = "-" if fv < 0 else ""
    av = abs(fv)
    if av >= 1e9:
        return f"{sinal}{fmt_num(av / 1e9)} BI"
    if av >= 1e6:
        return f"{sinal}{fmt_num(av / 1e6)} MI"
    if av >= 1e3:
        return f"{sinal}{fmt_num(av / 1e3)} mil"
    return f"{sinal}{fmt_num(av)}"


def parse_br_num(val: str) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace("%", "").replace(".", "").replace(",", ".")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fmt_decorrido(segs: float) -> str:
    s = max(0, int(segs))
    h, resto = divmod(s, 3600)
    m, r = divmod(resto, 60)
    if h:
        return f"{h}h {m:02d}m {r:02d}s"
    return f"{m}m {r:02d}s" if m else f"{s}s"