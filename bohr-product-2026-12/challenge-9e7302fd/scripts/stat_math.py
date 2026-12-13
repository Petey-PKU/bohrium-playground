#!/usr/bin/env python3
"""Pure-Python high-precision statistical distribution & audit verification math (v2.0).

Supports:
- Exact statcheck p-value recomputation for z, t(df), F(df1, df2), chi2(df), r(df)
  (including scientific notation & leading-dot p-values + half-ULP rounding envelopes)
- Confidence-interval (CI) ordering, estimate bracketing, symmetry, and p-alignment
- Exact Decimal k/N percentage consistency
- GRIM test for integer-scale means
- Two-sample Student & Welch t-test + Cohen's d / Hedges' g from summary stats (m, sd, n)
- 2x2 contingency table verifier: Pearson chi2, Yates chi2, EXACT two-tailed Fisher's test,
  Odds Ratio + 95% Woolf CI, Risk Ratio + 95% CI, Risk Difference
- Bonferroni / Benjamini-Hochberg FDR adjustment & approximate two-sample power N
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import math
import re
from typing import Any, Dict, List, Optional


def _betacf(a: float, b: float, x: float) -> float:
    max_iter, eps, fpmin = 300, 3.0e-14, 1.0e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    d = 1.0 / (fpmin if abs(d) < fpmin else d)
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (fpmin if abs(d) < fpmin else d)
        c = 1.0 + aa / c
        c = fpmin if abs(c) < fpmin else c
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (fpmin if abs(d) < fpmin else d)
        c = 1.0 + aa / c
        c = fpmin if abs(c) < fpmin else c
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc_reg(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_bt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    bt = math.exp(log_bt) if log_bt > -700 else 0.0
    if x < (a + 1.0) / (a + b + 2.0):
        return max(0.0, min(1.0, bt * _betacf(a, b, x) / a))
    return max(0.0, min(1.0, 1.0 - bt * _betacf(b, a, 1.0 - x) / b))


def gamma_q(a: float, x: float) -> float:
    if x <= 0.0:
        return 1.0
    if a <= 0.0:
        return 0.0
    if x < a + 1.0:
        ap, term = a, 1.0 / a
        total = term
        for _ in range(400):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-14:
                break
        log_p = -x + a * math.log(x) - math.lgamma(a)
        p = total * math.exp(log_p) if log_p > -700 else 0.0
        return max(0.0, min(1.0, 1.0 - p))
    fpmin = 1.0e-300
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b
    h = d
    for i in range(1, 400):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = 1.0 / (fpmin if abs(d) < fpmin else d)
        c = b + an / c
        c = fpmin if abs(c) < fpmin else c
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    log_q = -x + a * math.log(x) - math.lgamma(a)
    q = h * math.exp(log_q) if log_q > -700 else 0.0
    return max(0.0, min(1.0, q))


def p_from_z(z: float, two_tailed: bool = True) -> float:
    sf = 0.5 * math.erfc(abs(z) / math.sqrt(2.0))
    return min(1.0, 2.0 * sf) if two_tailed else sf


def p_from_t(t_val: float, df: float, two_tailed: bool = True) -> float:
    if df <= 0:
        raise ValueError("df must be positive")
    x = df / (df + t_val * t_val)
    p2 = betainc_reg(0.5 * df, 0.5, x)
    return p2 if two_tailed else 0.5 * p2


def p_from_f(f_val: float, df1: float, df2: float) -> float:
    if df1 <= 0 or df2 <= 0 or f_val < 0:
        raise ValueError("df1, df2 must be positive and F >= 0")
    if f_val == 0:
        return 1.0
    x = df2 / (df2 + df1 * f_val)
    return betainc_reg(0.5 * df2, 0.5 * df1, x)


def p_from_chi2(chi2_val: float, df: float) -> float:
    if df <= 0 or chi2_val < 0:
        raise ValueError("df must be positive and chi2 >= 0")
    return gamma_q(0.5 * df, 0.5 * chi2_val)


def p_from_r(r_val: float, df: float, two_tailed: bool = True) -> float:
    if df <= 0 or abs(r_val) > 1.0:
        raise ValueError("df must be positive and |r| <= 1")
    if abs(r_val) == 1.0:
        return 0.0
    t_val = r_val * math.sqrt(df / (1.0 - r_val * r_val))
    return p_from_t(t_val, df, two_tailed=two_tailed)


def parse_sci_number(num_str: str) -> tuple[float, float]:
    """Parse decimal, leading-dot (.018), or scientific notation (3.2x10^-4 / 1.2e-5).
    Returns (value, half_ulp_tolerance)."""
    s = num_str.strip().replace("−", "-").replace("–", "-")
    # Handle 3.2 × 10^-4 / 3.2 x 10-4
    m_sci = re.match(r"^([+-]?(?:\d+\.?\d*|\.\d+))\s*[×xX*]\s*10\s*\^?\s*([+-]?\d+)$", s)
    if m_sci:
        mant, exp = m_sci.group(1), int(m_sci.group(2))
        val = float(mant) * (10.0 ** exp)
        dec = len(mant.split(".", 1)[1]) if "." in mant else 0
        half = 0.5 * (10.0 ** (exp - dec))
        return val, half
    m_e = re.match(r"^([+-]?(?:\d+\.?\d*|\.\d+))[eE]([+-]?\d+)$", s)
    if m_e:
        mant, exp = m_e.group(1), int(m_e.group(2))
        val = float(s)
        dec = len(mant.split(".", 1)[1]) if "." in mant else 0
        half = 0.5 * (10.0 ** (exp - dec))
        return val, half
    val = float(s)
    dec = len(s.split(".", 1)[1]) if "." in s else 0
    half = 0.5 * (10.0 ** (-dec)) if dec > 0 else 0.005
    return val, half


def _count_decimals(num_str: str) -> int:
    s = num_str.strip()
    return len(s.split(".", 1)[1].rstrip()) if "." in s else 0


def evaluate_statcheck(
    test_type: str,
    stat_str: str,
    p_op: str,
    p_str: str,
    df1: Optional[float] = None,
    df2: Optional[float] = None,
    alpha: float = 0.05,
) -> Dict[str, Any]:
    stat_val, stat_half = parse_sci_number(stat_str)
    p_rep, p_half = parse_sci_number(p_str)
    tt = test_type.lower()

    def calc_p(sv: float, two_tailed: bool = True) -> float:
        if tt == "z":
            return p_from_z(sv, two_tailed=two_tailed)
        if tt == "t":
            assert df1 is not None
            return p_from_t(sv, df1, two_tailed=two_tailed)
        if tt == "f":
            assert df1 is not None and df2 is not None
            return p_from_f(max(0.0, sv), df1, df2)
        if tt in ("chi2", "chisq", "x2"):
            assert df1 is not None
            return p_from_chi2(max(0.0, sv), df1)
        if tt == "r":
            assert df1 is not None
            return p_from_r(max(-0.999999999, min(0.999999999, sv)), df1, two_tailed=two_tailed)
        raise ValueError(f"Unsupported test_type: {test_type}")

    p_exact = calc_p(stat_val, two_tailed=True)
    sv_lo = max(0.0, abs(stat_val) - stat_half)
    sv_hi = abs(stat_val) + stat_half
    if tt == "r":
        sv_hi = min(0.999999999, sv_hi)
    p_env_hi = calc_p(sv_lo, two_tailed=True)
    p_env_lo = calc_p(sv_hi, two_tailed=True)
    p_one_exact = calc_p(stat_val, two_tailed=False) if tt in ("t", "z", "r") else None

    op = p_op.strip()
    consistent = False
    if op in ("=", "=="):
        consistent = (p_rep + p_half + 1e-12 >= p_env_lo) and (p_rep - p_half - 1e-12 <= p_env_hi)
    elif op in ("<", "<="):
        consistent = p_env_lo <= p_rep + 1e-12
    elif op in (">", ">="):
        consistent = p_env_hi >= p_rep - 1e-12

    one_tailed_match = False
    if not consistent and p_one_exact is not None and op in ("=", "=="):
        p1_lo = calc_p(sv_hi, two_tailed=False)
        p1_hi = calc_p(sv_lo, two_tailed=False)
        if (p_rep + p_half + 1e-12 >= p1_lo) and (p_rep - p_half - 1e-12 <= p1_hi):
            one_tailed_match = True

    rep_sig = (p_rep < alpha) if op in ("=", "==", "<", "<=") else False
    if op in ("<", "<=") and p_rep <= alpha:
        rep_sig = True
    if op in (">", ">=") and p_rep >= alpha:
        rep_sig = False
    calc_sig = p_exact < alpha
    decision_error = (not consistent) and (not one_tailed_match) and (rep_sig != calc_sig)
    if p_env_lo < alpha < p_env_hi:
        decision_error = False

    if consistent:
        verdict, severity = "verified_consistent", "none"
    elif one_tailed_match:
        verdict, severity = "one_tailed_possible_unreported", "minor"
    elif decision_error:
        verdict, severity = "decision_error", "critical"
    else:
        verdict = "numeric_mismatch"
        severity = "major" if abs(p_exact - p_rep) >= 0.01 else "minor"

    return {
        "test_type": tt,
        "stat_reported": stat_str,
        "df1": df1,
        "df2": df2,
        "p_operator": op,
        "p_reported": p_str,
        "p_recomputed_two_tailed": round(p_exact, 8) if p_exact < 0.001 else round(p_exact, 6),
        "p_recomputed_one_tailed": (round(p_one_exact, 8) if p_one_exact < 0.001 else round(p_one_exact, 6)) if p_one_exact is not None else None,
        "p_rounding_envelope": [round(p_env_lo, 8) if p_env_lo < 0.001 else round(p_env_lo, 6), round(p_env_hi, 8) if p_env_hi < 0.001 else round(p_env_hi, 6)],
        "consistent": consistent,
        "one_tailed_match": one_tailed_match,
        "decision_error": decision_error,
        "verdict": verdict,
        "severity": severity,
    }


def evaluate_ci_consistency(
    estimate: float,
    ci_low: float,
    ci_high: float,
    scale: str = "linear",
    p_value: Optional[float] = None,
    p_op: str = "=",
    alpha: float = 0.05,
) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    if ci_low > ci_high:
        issues.append({"code": "CI_LOWER_EXCEEDS_UPPER", "severity": "critical", "detail": f"CI lower ({ci_low}) > upper ({ci_high})."})
    elif not (ci_low - 1e-9 <= estimate <= ci_high + 1e-9):
        issues.append({"code": "CI_DOES_NOT_BRACKET_ESTIMATE", "severity": "critical", "detail": f"Estimate ({estimate}) outside CI [{ci_low}, {ci_high}]."})

    symmetry_ratio: Optional[float] = None
    if not issues:
        if scale == "ratio" and estimate > 0 and ci_low > 0 and ci_high > 0:
            left = math.log(estimate) - math.log(ci_low)
            right = math.log(ci_high) - math.log(estimate)
            symmetry_ratio = round(min(left, right) / max(left, right, 1e-9), 4)
            if symmetry_ratio < 0.70 and max(left, right) > 0.05:
                issues.append({"code": "CI_LOG_ASYMMETRY_SUSPECT", "severity": "minor", "detail": f"Ratio CI [{ci_low}, {ci_high}] around {estimate} is log-asymmetric (ratio={symmetry_ratio}). Verify non-Wald/bootstrap CI."})
        elif scale == "linear":
            left, right = estimate - ci_low, ci_high - estimate
            symmetry_ratio = round(min(left, right) / max(left, right, 1e-9), 4)
            if symmetry_ratio < 0.70 and max(left, right) > 0.05:
                issues.append({"code": "CI_LINEAR_ASYMMETRY_SUSPECT", "severity": "minor", "detail": f"Linear CI [{ci_low}, {ci_high}] around {estimate} is asymmetric (ratio={symmetry_ratio}). Verify non-parametric/bootstrap CI."})

    if p_value is not None and not any(i["code"] == "CI_LOWER_EXCEEDS_UPPER" for i in issues):
        null_val = 1.0 if scale == "ratio" else 0.0
        ci_excl = (ci_low > null_val) or (ci_high < null_val)
        ci_incl = (ci_low < null_val < ci_high)
        p_sig = (p_value < alpha) if p_op in ("=", "==", "<", "<=") else False
        p_nonsig = (p_value > alpha) if p_op in ("=", "==", ">", ">=") else False
        if ci_excl and p_nonsig and p_value > 0.06:
            issues.append({"code": "CI_P_VALUE_CONTRADICTION", "severity": "critical", "detail": f"95% CI [{ci_low}, {ci_high}] excludes null ({null_val}) yet reported p {p_op} {p_value}."})
        elif ci_incl and p_sig and p_value < 0.04:
            issues.append({"code": "CI_P_VALUE_CONTRADICTION", "severity": "critical", "detail": f"95% CI [{ci_low}, {ci_high}] includes null ({null_val}) yet reported p {p_op} {p_value}."})

    return {"estimate": estimate, "ci": [ci_low, ci_high], "scale": scale, "symmetry_ratio": symmetry_ratio, "consistent": len(issues) == 0, "issues": issues}


def evaluate_percentage_consistency(k: int, n: int, reported_pct_str: str) -> Dict[str, Any]:
    if n <= 0:
        return {"consistent": False, "code": "INVALID_DENOMINATOR", "detail": f"Denominator N={n} must be positive."}
    if k < 0 or k > n:
        return {"consistent": False, "code": "COUNT_EXCEEDS_DENOMINATOR", "severity": "critical", "detail": f"k={k} outside [0, N={n}]."}
    rep = Decimal(reported_pct_str.strip().rstrip("%"))
    dec_places = _count_decimals(reported_pct_str.strip().rstrip("%"))
    exact = (Decimal(k) * Decimal("100")) / Decimal(n)
    half_ulp = Decimal("0.5") * (Decimal("10") ** (-dec_places))
    diff = abs(exact - rep)
    consistent = diff <= (half_ulp + Decimal("0.001"))
    return {
        "k": k, "n": n, "reported_pct": str(rep),
        "exact_pct": str(exact.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
        "abs_diff_pct_points": str(diff.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
        "consistent": consistent,
        "code": "VERIFIED_CONSISTENT" if consistent else "PERCENTAGE_ARITHMETIC_MISMATCH",
        "severity": "none" if consistent else ("major" if diff >= Decimal("1.0") else "minor"),
    }


def evaluate_two_sample_t(m1: float, sd1: float, n1: int, m2: float, sd2: float, n2: int) -> Dict[str, Any]:
    """Recompute exact Student pooled t, Welch t, Cohen's d, Hedges' g, and 95% CI from summary stats."""
    if n1 < 2 or n2 < 2 or sd1 < 0 or sd2 < 0:
        raise ValueError("Require n1>=2, n2>=2, sd>=0")
    diff = m1 - m2
    v1, v2 = sd1 * sd1, sd2 * sd2
    # Student pooled
    df_s = n1 + n2 - 2
    sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / df_s
    se_s = math.sqrt(sp2 * (1.0 / n1 + 1.0 / n2))
    t_s = diff / se_s if se_s > 1e-15 else 0.0
    p_s = p_from_t(t_s, df_s, two_tailed=True) if se_s > 1e-15 else (1.0 if abs(diff) <= 1e-15 else 0.0)
    # Welch
    se_w2 = v1 / n1 + v2 / n2
    se_w = math.sqrt(se_w2)
    t_w = diff / se_w if se_w > 1e-15 else 0.0
    denom_df = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
    df_w = (se_w2 ** 2) / denom_df if denom_df > 1e-18 else float(df_s)
    p_w = p_from_t(t_w, df_w, two_tailed=True) if se_w > 1e-15 else (1.0 if abs(diff) <= 1e-15 else 0.0)
    # Effect sizes
    sp = math.sqrt(sp2)
    cohens_d = (diff / sp) if sp > 1e-15 else None
    j_corr = 1.0 - 3.0 / (4.0 * df_s - 1.0) if df_s > 1 else 1.0
    hedges_g = (cohens_d * j_corr) if cohens_d is not None else None
    # Approx 95% t-crit via bisection on p_from_t
    lo, hi = 0.0, 20.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if p_from_t(mid, df_w) > 0.05:
            lo = mid
        else:
            hi = mid
    t_crit = 0.5 * (lo + hi)
    return {
        "mean_diff": round(diff, 6),
        "student_pooled": {"t": round(t_s, 4), "df": df_s, "p_two_tailed": round(p_s, 6), "se": round(se_s, 6)},
        "welch": {"t": round(t_w, 4), "df": round(df_w, 3), "p_two_tailed": round(p_w, 6), "se": round(se_w, 6), "ci95": [round(diff - t_crit * se_w, 6), round(diff + t_crit * se_w, 6)]},
        "cohens_d": round(cohens_d, 4) if cohens_d is not None else None,
        "hedges_g": round(hedges_g, 4) if hedges_g is not None else None,
    }


def evaluate_2x2_table(a: int, b: int, c: int, d: int) -> Dict[str, Any]:
    """Recompute Pearson chi2, Yates chi2, EXACT two-tailed Fisher p, OR/RR/RD + 95% CIs for 2x2 table [[a,b],[c,d]]."""
    if min(a, b, c, d) < 0:
        raise ValueError("2x2 counts must be non-negative")
    r1, r2 = a + b, c + d
    c1, c2 = a + c, b + d
    n = r1 + r2
    if n == 0 or r1 == 0 or r2 == 0 or c1 == 0 or c2 == 0:
        return {"ok": False, "error": "Degenerate margin in 2x2 table"}

    det = a * d - b * c
    chi2_p = (n * (det ** 2)) / (r1 * r2 * c1 * c2)
    p_chi2 = p_from_chi2(chi2_p, 1.0)
    yates_num = max(0.0, abs(det) - 0.5 * n)
    chi2_y = (n * (yates_num ** 2)) / (r1 * r2 * c1 * c2)
    p_yates = p_from_chi2(chi2_y, 1.0)

    # Exact two-tailed Fisher's exact test (sum of hypergeometric probs <= observed prob)
    def log_hg(x: int) -> float:
        return (
            math.lgamma(r1 + 1) - math.lgamma(x + 1) - math.lgamma(r1 - x + 1)
            + math.lgamma(r2 + 1) - math.lgamma(c1 - x + 1) - math.lgamma(r2 - (c1 - x) + 1)
            - (math.lgamma(n + 1) - math.lgamma(c1 + 1) - math.lgamma(c2 + 1))
        )

    lo_x = max(0, c1 - r2)
    hi_x = min(r1, c1)
    p_obs = math.exp(log_hg(a))
    p_fisher = 0.0
    for x in range(lo_x, hi_x + 1):
        px = math.exp(log_hg(x))
        if px <= p_obs * (1.0 + 1e-10):
            p_fisher += px
    p_fisher = min(1.0, p_fisher)

    # Odds Ratio + Woolf 95% CI (Haldane +0.5 if any cell is zero)
    aa, bb, cc, dd = (a + 0.5, b + 0.5, c + 0.5, d + 0.5) if min(a, b, c, d) == 0 else (float(a), float(b), float(c), float(d))
    or_val = (aa * dd) / (bb * cc)
    se_log_or = math.sqrt(1.0 / aa + 1.0 / bb + 1.0 / cc + 1.0 / dd)
    or_ci = [round(math.exp(math.log(or_val) - 1.959964 * se_log_or), 4), round(math.exp(math.log(or_val) + 1.959964 * se_log_or), 4)]

    # Risk Ratio & Risk Difference (treating col1 as event)
    risk1, risk2 = a / r1, c / r2
    rr_val = (aa / (aa + bb)) / (cc / (cc + dd))
    se_log_rr = math.sqrt(bb / (aa * (aa + bb)) + dd / (cc * (cc + dd)))
    rr_ci = [round(math.exp(math.log(rr_val) - 1.959964 * se_log_rr), 4), round(math.exp(math.log(rr_val) + 1.959964 * se_log_rr), 4)]

    return {
        "ok": True,
        "table": [[a, b], [c, d]],
        "n": n,
        "pearson_chi2": round(chi2_p, 4),
        "pearson_p": round(p_chi2, 6),
        "yates_chi2": round(chi2_y, 4),
        "yates_p": round(p_yates, 6),
        "fisher_exact_p_two_tailed": round(p_fisher, 6),
        "odds_ratio": round(or_val, 4),
        "odds_ratio_ci95": or_ci,
        "risk_ratio": round(rr_val, 4),
        "risk_ratio_ci95": rr_ci,
        "risk_difference": round(risk1 - risk2, 4),
    }


def evaluate_grim(mean_str: str, n: int) -> Dict[str, Any]:
    dec = _count_decimals(mean_str)
    if n <= 0:
        return {"applicable": False, "reason": "N must be positive"}
    if n >= 10 ** dec:
        return {"applicable": False, "reason": f"GRIM not diagnostic when N ({n}) >= 10^{dec}."}
    m = Decimal(mean_str.strip())
    half_ulp = Decimal("0.5") * (Decimal("10") ** (-dec))
    lo, hi = (m - half_ulp) * Decimal(n), (m + half_ulp) * Decimal(n)
    possible = int(math.ceil(float(lo) - 1e-12)) <= int(math.floor(float(hi) + 1e-12))
    return {"applicable": True, "mean_reported": mean_str, "n": n, "possible_for_integer_data": possible, "scaled_interval": [round(float(lo), 4), round(float(hi), 4)], "note": "Applies strictly to integer-valued measurements with no missing items."}


def adjust_pvalues(p_values: List[float], method: str = "bh") -> List[float]:
    m = len(p_values)
    if m == 0:
        return []
    if method.lower() == "bonferroni":
        return [min(1.0, round(p * m, 6)) for p in p_values]
    indexed = sorted(enumerate(p_values), key=lambda x: x[1])
    adj = [0.0] * m
    running_min = 1.0
    for rank in range(m, 0, -1):
        orig_idx, p = indexed[rank - 1]
        running_min = min(running_min, p * m / rank)
        adj[orig_idx] = min(1.0, round(running_min, 6))
    return adj


def approx_two_sample_n(effect_d: float, alpha: float = 0.05, power: float = 0.80, two_tailed: bool = True) -> Dict[str, Any]:
    def inv_norm(p: float) -> float:
        lo, hi = -8.0, 8.0
        for _ in range(80):
            mid = 0.5 * (lo + hi)
            if 0.5 * (1.0 + math.erf(mid / math.sqrt(2.0))) < p:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)

    if effect_d <= 0:
        raise ValueError("effect_d must be > 0")
    z_alpha = inv_norm(1.0 - (alpha / 2.0 if two_tailed else alpha))
    z_beta = inv_norm(power)
    n_per_group = math.ceil(2.0 * ((z_alpha + z_beta) / effect_d) ** 2)
    return {"effect_d": effect_d, "alpha": alpha, "power": power, "two_tailed": two_tailed, "n_per_group_approx": n_per_group, "total_n_two_arms_approx": 2 * n_per_group}
