#!/usr/bin/env python3
"""Pure-Python Full-Precision Statistical Verification Core (v3.1).

Hardened against all adversarial edge cases:
1. True integer half-ULP rounding envelope (half = 0.5 when dec == 0); bare `100` NEVER parsed as `10^0`.
2. Relative numerical tolerance on extreme tiny p-values (e.g., `z=8, p=1e-30` is properly rejected).
3. Selected-tail full-precision preservation (`p_selected_exact_full` + `p_exact_full`) and uniform
   keys even on domain/parse errors (zero KeyErrors downstream).
4. Scale-invariant Student & Welch two-sample t-test, cleanly flagging degenerate zero-SD inputs
   (`inferential_valid: False`) instead of fabricating p=0.
5. Crash-free percentage consistency for k > n and n <= 0 with uniform output schema.
6. Strict validation of multiple-testing adjustment methods (`bonferroni`, `holm`, `bh`).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
import re
from typing import Any, Dict, List, Optional, Tuple


def _betacf(a: float, b: float, x: float) -> float:
    max_iter, eps, fpmin = 400, 3.0e-15, 1.0e-300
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
    log_bt = (
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log(1.0 - x)
    )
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
        for _ in range(500):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-15:
                break
        log_p = -x + a * math.log(x) - math.lgamma(a)
        p = total * math.exp(log_p) if log_p > -700 else 0.0
        return max(0.0, min(1.0, 1.0 - p))
    fpmin = 1.0e-300
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b
    h = d
    for i in range(1, 500):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = 1.0 / (fpmin if abs(d) < fpmin else d)
        c = b + an / c
        c = fpmin if abs(c) < fpmin else c
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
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


def _count_decimals(num_str: str) -> int:
    s = num_str.strip()
    return len(s.split(".", 1)[1].rstrip()) if "." in s else 0


_SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")


def parse_sci_number(num_str: str) -> Tuple[float, float]:
    """Parse decimal, leading-dot (.018), integer (100, 2), or scientific notation (3.2x10^-4 / 1.2e-5).

    CRITICAL FIX (v3.1): Bare power-of-10 requires explicit caret `^` or explicit sign `[+-]`
    (or superscript), so ordinary integers like `100` ALWAYS parse as 100.0 (never 10^0=1.0!).
    """
    raw = str(num_str).strip()
    # Translate Unicode superscripts attached to 10 (e.g. 10⁻⁴ -> 10^-4)
    if any(ch in raw for ch in "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻"):
        raw = re.sub(
            r"10([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)",
            lambda m: "10^" + m.group(1).translate(_SUPERSCRIPT_MAP),
            raw,
        )
    s = raw.replace("−", "-").replace("–", "-").replace(",", "")

    # Explicit 10^-4, 10^(-4), 10^{-4}, or 10-4 (never matches bare `100`!)
    exp_grp = r"(?:\s*\^\s*(?:\(\s*([+-]?\d+)\s*\)|\{\s*([+-]?\d+)\s*\}|([+-]?\d+))|([+-]\d+))"
    m_pow10 = re.match(rf"^([+-]?)10{exp_grp}$", s)
    if m_pow10:
        sign = -1.0 if m_pow10.group(1) == "-" else 1.0
        exp_s = next(g for g in m_pow10.groups()[1:] if g is not None)
        exp = int(exp_s)
        val = sign * (10.0 ** exp)
        half = 0.5 * (10.0 ** exp)
        return val, half

    # Explicit mantissa × 10^exp / 10^(-exp) / 10^{-exp}
    m_sci = re.match(rf"^([+-]?(?:\d+\.?\d*|\.\d+))\s*[×xX*·]\s*10{exp_grp}$", s)
    if m_sci:
        mant = m_sci.group(1)
        exp_s = next(g for g in m_sci.groups()[1:] if g is not None)
        exp = int(exp_s)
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
    half = 0.5 * (10.0 ** (-dec))  # dec == 0 -> 0.5 (true integer rounding envelope)
    return val, half


def _fmt_p(p: float) -> float:
    if p == 0.0:
        return 0.0
    if p < 1e-4:
        return float(f"{p:.6e}")
    return round(p, 6)


def _statcheck_error_record(
    tt: str, stat_str: Any, df1: Optional[float], df2: Optional[float],
    p_op: str, p_str: Any, classification: str, verdict: str, severity: str, detail: str,
) -> Dict[str, Any]:
    return {
        "test_type": tt,
        "stat_reported": str(stat_str),
        "df1": df1,
        "df2": df2,
        "p_operator": p_op,
        "p_reported": str(p_str),
        "tailed_assumed": None,
        "p_recomputed_two_tailed": None,
        "p_recomputed_one_tailed": None,
        "p_exact_full": None,
        "p_selected_exact_full": None,
        "p_rounding_envelope": None,
        "p_rounding_envelope_full": None,
        "consistent": False,
        "one_tailed_match": False,
        "decision_error": severity == "critical",
        "classification": classification,
        "verdict": verdict,
        "severity": severity,
        "detail": detail,
    }


def evaluate_statcheck(
    test_type: str,
    stat_str: str,
    p_op: str,
    p_str: str,
    df1: Optional[float] = None,
    df2: Optional[float] = None,
    alpha: float = 0.05,
    tailed: str = "two",
) -> Dict[str, Any]:
    """Exact statcheck p-value recomputation with true half-ULP envelopes & relative tiny-p tolerance."""
    tt = test_type.lower().strip()
    if tt in ("chisq", "x2", "chi-square", "chi²"):
        tt = "chi2"

    try:
        stat_val, stat_half = parse_sci_number(str(stat_str))
        p_rep, p_half = parse_sci_number(str(p_str))
    except Exception as exc:
        return _statcheck_error_record(tt, stat_str, df1, df2, p_op, p_str, "not_applicable", "parse_error", "none", f"Could not parse numbers: {exc}")

    if not math.isfinite(stat_val) or not math.isfinite(p_rep):
        return _statcheck_error_record(tt, stat_str, df1, df2, p_op, p_str, "not_applicable", "non_finite_input", "none", "Non-finite statistic or p-value.")

    if p_rep < 0.0 or p_rep > 1.0:
        return _statcheck_error_record(tt, stat_str, df1, df2, p_op, p_str, "contradiction", "impossible_p_value", "critical", f"Reported p-value {p_rep} outside [0, 1].")
    if tt in ("t", "chi2", "r") and (df1 is None or df1 <= 0):
        return _statcheck_error_record(tt, stat_str, df1, df2, p_op, p_str, "not_applicable", "invalid_df", "none", f"Missing or non-positive df1={df1} for {tt}.")
    if tt == "f" and (df1 is None or df2 is None or df1 <= 0 or df2 <= 0 or stat_val < 0):
        return _statcheck_error_record(tt, stat_str, df1, df2, p_op, p_str, "not_applicable", "invalid_domain", "none", f"Invalid F domain: F={stat_val}, df=({df1}, {df2}).")
    if tt == "chi2" and stat_val < 0:
        return _statcheck_error_record(tt, stat_str, df1, df2, p_op, p_str, "contradiction", "negative_chi2", "critical", f"Chi-square statistic cannot be negative ({stat_val}).")
    if tt == "r" and abs(stat_val) > 1.0:
        return _statcheck_error_record(tt, stat_str, df1, df2, p_op, p_str, "contradiction", "impossible_correlation", "critical", f"Pearson r={stat_val} outside [-1, 1].")

    def calc_p(sv: float, two_t: bool = True) -> float:
        if tt == "z":
            return p_from_z(sv, two_tailed=two_t)
        if tt == "t":
            assert df1 is not None
            return p_from_t(sv, df1, two_tailed=two_t)
        if tt == "f":
            assert df1 is not None and df2 is not None
            return p_from_f(max(0.0, sv), df1, df2)
        if tt == "chi2":
            assert df1 is not None
            return p_from_chi2(max(0.0, sv), df1)
        if tt == "r":
            assert df1 is not None
            return p_from_r(max(-0.9999999999, min(0.9999999999, sv)), df1, two_tailed=two_t)
        raise ValueError(f"Unsupported test_type: {test_type}")

    can_be_one_tailed = tt in ("t", "z", "r")
    primary_two_tailed = not (tailed == "one" and can_be_one_tailed)

    sv_lo = max(0.0, abs(stat_val) - stat_half)
    sv_hi = abs(stat_val) + stat_half
    if tt == "r":
        sv_hi = min(0.9999999999, sv_hi)

    p_exact_2 = calc_p(stat_val, two_t=True)
    p_env_hi_2 = calc_p(sv_lo, two_t=True)
    p_env_lo_2 = calc_p(sv_hi, two_t=True)

    p_exact_1 = calc_p(stat_val, two_t=False) if can_be_one_tailed else None
    p_env_hi_1 = calc_p(sv_lo, two_t=False) if can_be_one_tailed else None
    p_env_lo_1 = calc_p(sv_hi, two_t=False) if can_be_one_tailed else None

    p_exact = p_exact_2 if primary_two_tailed else (p_exact_1 if p_exact_1 is not None else p_exact_2)
    p_env_lo = p_env_lo_2 if primary_two_tailed else (p_env_lo_1 if p_env_lo_1 is not None else p_env_lo_2)
    p_env_hi = p_env_hi_2 if primary_two_tailed else (p_env_hi_1 if p_env_hi_1 is not None else p_env_hi_2)

    op = p_op.strip().replace("≤", "<=").replace("≥", ">=")
    p_s_clean = str(p_str).strip()
    if "." not in p_s_clean and "e" not in p_s_clean.lower() and "10" not in p_s_clean:
        p_half = 0.005 if p_rep in (0.0, 1.0) else p_half

    def _op_matches(lo: float, hi: float) -> bool:
        # Scale epsilon strictly to the specific bound being tested (prevents hi=1e-102 masking lo=4e-112 vs p=1e-200!)
        eps_lo = 1e-9 * max(p_rep, p_half, lo, 1e-300)
        eps_hi = 1e-9 * max(p_rep, p_half, hi, 1e-300)
        if op in ("=", "=="):
            return (p_rep + p_half + eps_lo >= lo) and (p_rep - p_half - eps_hi <= hi)
        if op in ("<", "<="):
            return lo <= p_rep + eps_lo
        if op in (">", ">="):
            return hi >= p_rep - eps_hi
        return False

    consistent = _op_matches(p_env_lo, p_env_hi)

    # For directional one-tailed tests (z/t/r), an opposite-sign statistic yields complementary tail 1 - p_one!
    one_tailed_comp_match = False
    if not consistent and can_be_one_tailed and p_env_lo_1 is not None and p_env_hi_1 is not None:
        comp_lo, comp_hi = 1.0 - p_env_hi_1, 1.0 - p_env_lo_1
        if not primary_two_tailed and stat_val < 0 and _op_matches(comp_lo, comp_hi):
            consistent = True
            p_exact = 1.0 - (p_exact_1 if p_exact_1 is not None else 0.0)
            p_env_lo, p_env_hi = comp_lo, comp_hi
        elif primary_two_tailed and stat_val < 0 and _op_matches(comp_lo, comp_hi):
            one_tailed_comp_match = True

    one_tailed_match = one_tailed_comp_match
    if not consistent and not one_tailed_match and primary_two_tailed and can_be_one_tailed and p_env_lo_1 is not None and p_env_hi_1 is not None:
        one_tailed_match = _op_matches(p_env_lo_1, p_env_hi_1)

    if tailed == "auto" and one_tailed_match:
        consistent = True
        p_exact = p_exact_1 if p_exact_1 is not None else p_exact
        p_env_lo = p_env_lo_1 if p_env_lo_1 is not None else p_env_lo
        p_env_hi = p_env_hi_1 if p_env_hi_1 is not None else p_env_hi

    rep_sig = (p_rep < alpha) if op in ("=", "==") else (p_rep <= alpha if op in ("<", "<=") else False)
    if op in (">", ">=") and p_rep >= alpha:
        rep_sig = False
    calc_sig = p_exact < alpha
    decision_error = (not consistent) and (not one_tailed_match) and (rep_sig != calc_sig)
    if p_env_lo <= alpha <= p_env_hi:
        decision_error = False
    if op in ("=", "==") and (p_rep - p_half <= alpha <= p_rep + p_half):
        decision_error = False

    if consistent:
        classification, verdict, severity = "verified", "verified_consistent", "none"
    elif one_tailed_match:
        classification, verdict, severity = "ambiguous", "one_tailed_possible_unreported", "minor"
    elif decision_error:
        classification, verdict, severity = "contradiction", "decision_error", "critical"
    else:
        classification = "contradiction"
        verdict = "numeric_mismatch"
        gap = min(abs(p_env_lo - p_rep), abs(p_env_hi - p_rep))
        severity = "major" if gap >= 0.01 else "minor"

    return {
        "test_type": tt,
        "stat_reported": str(stat_str),
        "df1": df1,
        "df2": df2,
        "p_operator": op,
        "p_reported": str(p_str),
        "tailed_assumed": "two" if primary_two_tailed else "one",
        "p_recomputed_two_tailed": _fmt_p(p_exact_2),
        "p_recomputed_one_tailed": _fmt_p(p_exact_1) if p_exact_1 is not None else None,
        "p_exact_full": p_exact_2,
        "p_selected_exact_full": p_exact,
        "p_rounding_envelope": [_fmt_p(p_env_lo), _fmt_p(p_env_hi)],
        "p_rounding_envelope_full": [p_env_lo, p_env_hi],
        "consistent": consistent,
        "one_tailed_match": one_tailed_match,
        "decision_error": decision_error,
        "classification": classification,
        "verdict": verdict,
        "severity": severity,
        "detail": (
            f"Recomputed {'two' if primary_two_tailed else 'one'}-tailed p={_fmt_p(p_exact)} "
            f"(envelope [{_fmt_p(p_env_lo)}, {_fmt_p(p_env_hi)}]) vs reported p {op} {p_str}."
        ),
    }


def evaluate_ci_consistency(
    estimate: float,
    ci_low: float,
    ci_high: float,
    scale: str = "linear",
    p_value: Optional[float] = None,
    p_op: str = "=",
    alpha: float = 0.05,
    p_binding_confidence: str = "direct",
) -> Dict[str, Any]:
    """Check CI ordering, estimate bracketing, symmetry, and p-value compatibility."""
    if p_value is not None and (not math.isfinite(p_value) or p_value < 0.0 or p_value > 1.0):
        raise ValueError(f"CI p_value {p_value!r} out of valid range [0, 1].")
    issues: List[Dict[str, Any]] = []
    if ci_low > ci_high:
        issues.append({
            "code": "CI_LOWER_EXCEEDS_UPPER",
            "classification": "contradiction",
            "severity": "critical",
            "detail": f"CI lower bound ({ci_low}) exceeds upper bound ({ci_high}).",
        })
    elif not (ci_low - 1e-9 <= estimate <= ci_high + 1e-9):
        issues.append({
            "code": "CI_DOES_NOT_BRACKET_ESTIMATE",
            "classification": "contradiction",
            "severity": "critical",
            "detail": f"Point estimate ({estimate}) falls outside CI [{ci_low}, {ci_high}].",
        })

    symmetry_ratio: Optional[float] = None
    if not issues:
        if scale == "ratio" and estimate > 0 and ci_low > 0 and ci_high > 0:
            left = math.log(estimate) - math.log(ci_low)
            right = math.log(ci_high) - math.log(estimate)
            symmetry_ratio = round(min(left, right) / max(left, right, 1e-12), 4)
            if symmetry_ratio < 0.70 and max(left, right) > 0.05:
                issues.append({
                    "code": "CI_LOG_ASYMMETRY_SUSPECT",
                    "classification": "ambiguous",
                    "severity": "none",
                    "detail": f"Ratio CI [{ci_low}, {ci_high}] around {estimate} is log-asymmetric (ratio={symmetry_ratio}); verify exact/profile/bootstrap CI.",
                })
        elif scale == "linear":
            left, right = estimate - ci_low, ci_high - estimate
            symmetry_ratio = round(min(left, right) / max(left, right, 1e-12), 4)
            if symmetry_ratio < 0.70 and max(left, right) > 0.05:
                issues.append({
                    "code": "CI_LINEAR_ASYMMETRY_SUSPECT",
                    "classification": "ambiguous",
                    "severity": "none",
                    "detail": f"Linear CI [{ci_low}, {ci_high}] around {estimate} is asymmetric (ratio={symmetry_ratio}); verify non-parametric/bootstrap CI.",
                })

    if p_value is not None and not any(i["code"] == "CI_LOWER_EXCEEDS_UPPER" for i in issues):
        null_val = 1.0 if scale == "ratio" else 0.0
        ci_excl = (ci_low > null_val) or (ci_high < null_val)
        ci_incl = (ci_low < null_val < ci_high)
        op = p_op.strip().replace("≤", "<=").replace("≥", ">=")
        p_sig = (p_value < alpha) if op in ("=", "==", "<", "<=") else False
        p_nonsig = (p_value > alpha) if op in ("=", "==", ">", ">=") else False
        is_contradiction = (ci_excl and p_nonsig and p_value > 0.06) or (ci_incl and p_sig and p_value < 0.04)
        if is_contradiction:
            if p_binding_confidence == "direct":
                issues.append({
                    "code": "CI_P_VALUE_CONTRADICTION",
                    "classification": "contradiction",
                    "severity": "critical",
                    "detail": f"95% CI [{ci_low}, {ci_high}] ({'excludes' if ci_excl else 'includes'} null {null_val}) conflicts with directly paired p {op} {p_value}.",
                })
            else:
                issues.append({
                    "code": "CI_P_VALUE_AMBIGUOUS_BINDING",
                    "classification": "ambiguous",
                    "severity": "none",
                    "detail": f"95% CI [{ci_low}, {ci_high}] appears incompatible with nearby p {op} {p_value}, but p-value binding was non-adjacent; verify whether p belongs to an interaction/other test.",
                })

    has_contra = any(i["classification"] == "contradiction" for i in issues)
    has_ambig = any(i["classification"] == "ambiguous" for i in issues)
    classification = "contradiction" if has_contra else ("ambiguous" if has_ambig else "verified")
    return {
        "estimate": estimate,
        "ci": [ci_low, ci_high],
        "scale": scale,
        "p_value": p_value,
        "p_op": p_op if p_value is not None else None,
        "p_binding_confidence": p_binding_confidence if p_value is not None else None,
        "symmetry_ratio": symmetry_ratio,
        "consistent": not has_contra and not has_ambig,
        "classification": classification,
        "issues": issues,
    }


def evaluate_percentage_consistency(k: int, n: int, reported_pct_str: str) -> Dict[str, Any]:
    """Exact Decimal k/N percentage consistency with uniform crash-free schema."""
    clean_rep = str(reported_pct_str).strip().rstrip("%").strip()
    try:
        rep = Decimal(clean_rep)
    except InvalidOperation:
        return {
            "k": k, "n": n, "reported_pct": str(reported_pct_str),
            "exact_pct": None, "abs_diff_pct_points": None,
            "consistent": False, "classification": "not_applicable",
            "code": "INVALID_REPORTED_PCT", "severity": "none",
            "detail": f"Cannot parse reported percentage {reported_pct_str!r}.",
        }

    if n <= 0:
        return {
            "k": k, "n": n, "reported_pct": str(rep),
            "exact_pct": None, "abs_diff_pct_points": None,
            "consistent": False, "classification": "contradiction",
            "code": "INVALID_DENOMINATOR", "severity": "critical",
            "detail": f"Denominator N={n} must be positive.",
        }

    exact = (Decimal(k) * Decimal("100")) / Decimal(n)
    dec_places = _count_decimals(clean_rep)
    half_ulp = Decimal("0.5") * (Decimal("10") ** (-dec_places))
    diff = abs(exact - rep)
    exact_q = str(exact.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
    diff_q = str(diff.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))

    if k < 0 or k > n:
        return {
            "k": k, "n": n, "reported_pct": str(rep),
            "exact_pct": exact_q, "abs_diff_pct_points": diff_q,
            "consistent": False, "classification": "contradiction",
            "code": "COUNT_EXCEEDS_DENOMINATOR", "severity": "major",
            "detail": f"Numerator k={k} outside [0, N={n}] (k/N={exact_q}% vs reported {rep}%); verify whether ratio/multi-event rate or numerator/denominator error.",
        }

    consistent = diff <= (half_ulp + Decimal("0.0001"))
    return {
        "k": k, "n": n, "reported_pct": str(rep),
        "exact_pct": exact_q, "abs_diff_pct_points": diff_q,
        "consistent": consistent,
        "classification": "verified" if consistent else "contradiction",
        "code": "VERIFIED_CONSISTENT" if consistent else "PERCENTAGE_ARITHMETIC_MISMATCH",
        "severity": "none" if consistent else ("major" if diff >= Decimal("1.0") else "minor"),
        "detail": (
            f"{k}/{n} = {exact_q}% matches reported {rep}% within rounding."
            if consistent
            else f"{k}/{n} = {exact_q}%, differing from reported {rep}% by {diff_q} percentage points."
        ),
    }


def evaluate_two_sample_t(m1: float, sd1: float, n1: int, m2: float, sd2: float, n2: int) -> Dict[str, Any]:
    """Scale-invariant Student pooled & Welch two-sample t-test + Cohen's d / Hedges' g."""
    if n1 < 2 or n2 < 2 or sd1 < 0 or sd2 < 0:
        raise ValueError("Require n1>=2, n2>=2, sd>=0")

    diff = m1 - m2
    df_s = n1 + n2 - 2

    # Degenerate zero-variance guard: NEVER fabricate inferential p=0 or p=1 when both SDs are 0!
    if sd1 == 0.0 and sd2 == 0.0:
        return {
            "inferential_valid": False,
            "mean_diff": diff,
            "note": "Both groups have zero within-group SD; parametric two-sample t-test is degenerate (SE=0).",
            "student_pooled": {"t": None, "df": df_s, "p_two_tailed": None, "p_exact_full": None, "se": 0.0},
            "welch": {"t": None, "df": None, "p_two_tailed": None, "p_exact_full": None, "se": 0.0, "ci95": None},
            "cohens_d": None,
            "hedges_g": None,
        }

    scale = max(abs(m1), abs(m2), sd1, sd2)
    u1, u2 = m1 / scale, m2 / scale
    s1, s2 = sd1 / scale, sd2 / scale
    udiff = u1 - u2
    v1, v2 = s1 * s1, s2 * s2

    sp2_u = ((n1 - 1) * v1 + (n2 - 1) * v2) / df_s
    se_s_u = math.sqrt(sp2_u * (1.0 / n1 + 1.0 / n2))
    t_s = udiff / se_s_u
    p_s = p_from_t(t_s, df_s, two_tailed=True)

    a1, a2 = v1 / n1, v2 / n2
    se_w2_u = a1 + a2
    se_w_u = math.sqrt(se_w2_u)
    t_w = udiff / se_w_u
    denom_df = (a1 * a1) / (n1 - 1) + (a2 * a2) / (n2 - 1)
    df_w = (se_w2_u * se_w2_u) / denom_df if denom_df > 0.0 else float(df_s)
    p_w = p_from_t(t_w, df_w, two_tailed=True)

    se_s = se_s_u * scale
    se_w = se_w_u * scale

    sp_u = math.sqrt(sp2_u)
    cohens_d = (udiff / sp_u) if sp_u > 0.0 else None
    j_corr = 1.0 - 3.0 / (4.0 * df_s - 1.0) if df_s > 1 else 1.0
    hedges_g = (cohens_d * j_corr) if cohens_d is not None else None

    lo, hi = 0.0, 20.0
    while p_from_t(hi, df_w) > 0.05 and hi < 1e6:
        hi *= 2.0
    for _ in range(70):
        mid = 0.5 * (lo + hi)
        if p_from_t(mid, df_w) > 0.05:
            lo = mid
        else:
            hi = mid
    t_crit = 0.5 * (lo + hi)

    return {
        "inferential_valid": True,
        "mean_diff": diff,
        "student_pooled": {
            "t": round(t_s, 6),
            "df": df_s,
            "p_two_tailed": _fmt_p(p_s),
            "p_exact_full": p_s,
            "se": se_s,
        },
        "welch": {
            "t": round(t_w, 6),
            "df": round(df_w, 6),
            "p_two_tailed": _fmt_p(p_w),
            "p_exact_full": p_w,
            "se": se_w,
            "ci95": [diff - t_crit * se_w, diff + t_crit * se_w],
        },
        "cohens_d": round(cohens_d, 6) if cohens_d is not None else None,
        "hedges_g": round(hedges_g, 6) if hedges_g is not None else None,
    }


def evaluate_2x2_table(a: int, b: int, c: int, d: int) -> Dict[str, Any]:
    """Recompute Pearson chi2, Yates chi2, EXACT two-tailed Fisher p, OR/RR/RD + 95% CIs."""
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

    def log_hg(x: int) -> float:
        return (
            math.lgamma(r1 + 1) - math.lgamma(x + 1) - math.lgamma(r1 - x + 1)
            + math.lgamma(r2 + 1) - math.lgamma(c1 - x + 1) - math.lgamma(r2 - (c1 - x) + 1)
            - (math.lgamma(n + 1) - math.lgamma(c1 + 1) - math.lgamma(c2 + 1))
        )

    lo_x = max(0, c1 - r2)
    hi_x = min(r1, c1)
    log_p_obs = log_hg(a)
    tail_logs = [lp for x in range(lo_x, hi_x + 1) if (lp := log_hg(x)) <= log_p_obs + 1e-10]
    if tail_logs:
        m_log = max(tail_logs)
        p_fisher = min(1.0, math.exp(m_log) * sum(math.exp(lp - m_log) for lp in tail_logs))
    else:
        p_fisher = 0.0

    haldane = min(a, b, c, d) == 0
    aa, bb, cc, dd = (a + 0.5, b + 0.5, c + 0.5, d + 0.5) if haldane else (float(a), float(b), float(c), float(d))
    or_val = (aa * dd) / (bb * cc)
    se_log_or = math.sqrt(1.0 / aa + 1.0 / bb + 1.0 / cc + 1.0 / dd)
    or_ci = [
        round(math.exp(math.log(or_val) - 1.9599639845 * se_log_or), 6),
        round(math.exp(math.log(or_val) + 1.9599639845 * se_log_or), 6),
    ]

    risk1, risk2 = a / r1, c / r2
    rr_val = (aa / (aa + bb)) / (cc / (cc + dd))
    se_log_rr = math.sqrt(bb / (aa * (aa + bb)) + dd / (cc * (cc + dd)))
    rr_ci = [
        round(math.exp(math.log(rr_val) - 1.9599639845 * se_log_rr), 6),
        round(math.exp(math.log(rr_val) + 1.9599639845 * se_log_rr), 6),
    ]

    return {
        "ok": True,
        "table": [[a, b], [c, d]],
        "n": n,
        "haldane_correction_used": haldane,
        "pearson_chi2": round(chi2_p, 6),
        "pearson_p": _fmt_p(p_chi2),
        "yates_chi2": round(chi2_y, 6),
        "yates_p": _fmt_p(p_yates),
        "fisher_exact_p_two_tailed": _fmt_p(p_fisher),
        "odds_ratio": round(or_val, 6),
        "odds_ratio_ci95": or_ci,
        "risk_ratio": round(rr_val, 6),
        "risk_ratio_ci95": rr_ci,
        "risk_difference": round(risk1 - risk2, 6),
    }


def evaluate_grim(mean_str: str, n: int) -> Dict[str, Any]:
    s = str(mean_str).strip()
    dec = _count_decimals(s)
    if n <= 0:
        return {"applicable": False, "reason": "N must be positive"}
    if n >= 10 ** dec:
        return {"applicable": False, "reason": f"GRIM not diagnostic when N ({n}) >= 10^{dec}."}
    m = Decimal(s)
    half_ulp = Decimal("0.5") * (Decimal("10") ** (-dec))
    lo, hi = (m - half_ulp) * Decimal(n), (m + half_ulp) * Decimal(n)
    possible = int(math.ceil(float(lo) - 1e-12)) <= int(math.floor(float(hi) + 1e-12))
    return {
        "applicable": True,
        "mean_reported": s,
        "n": n,
        "possible_for_integer_data": possible,
        "scaled_interval": [round(float(lo), 4), round(float(hi), 4)],
        "note": "Applies strictly to integer-valued measurements with no missing items.",
    }


def adjust_pvalues(p_values: List[float], method: str = "bh") -> List[float]:
    meth = method.lower().strip()
    if meth not in ("bonferroni", "holm", "bh"):
        raise ValueError(f"Unsupported p-value adjustment method: {method!r} (expected 'bonferroni', 'holm', or 'bh').")
    for p in p_values:
        if not math.isfinite(p) or p < 0.0 or p > 1.0:
            raise ValueError(f"p-value {p!r} out of valid range [0, 1].")
    m = len(p_values)
    if m == 0:
        return []
    if meth == "bonferroni":
        return [min(1.0, _fmt_p(p * m)) for p in p_values]
    if meth == "holm":
        indexed = sorted(enumerate(p_values), key=lambda x: x[1])
        adj = [0.0] * m
        running_max = 0.0
        for rank, (orig_idx, p) in enumerate(indexed):
            running_max = max(running_max, p * (m - rank))
            adj[orig_idx] = min(1.0, _fmt_p(running_max))
        return adj
    indexed = sorted(enumerate(p_values), key=lambda x: x[1])
    adj = [0.0] * m
    running_min = 1.0
    for rank in range(m, 0, -1):
        orig_idx, p = indexed[rank - 1]
        running_min = min(running_min, p * m / rank)
        adj[orig_idx] = min(1.0, _fmt_p(running_min))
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

    if effect_d <= 0 or not (0.0 < alpha < 1.0) or not (0.0 < power < 1.0):
        raise ValueError("Require effect_d > 0, 0 < alpha < 1, 0 < power < 1")
    z_alpha = inv_norm(1.0 - (alpha / 2.0 if two_tailed else alpha))
    z_beta = inv_norm(power)
    n_per_group = math.ceil(2.0 * ((z_alpha + z_beta) / effect_d) ** 2)
    return {
        "effect_d": effect_d,
        "alpha": alpha,
        "power": power,
        "two_tailed": two_tailed,
        "n_per_group_approx": n_per_group,
        "total_n_two_arms_approx": 2 * n_per_group,
    }
