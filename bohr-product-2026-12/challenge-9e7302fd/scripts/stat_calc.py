#!/usr/bin/env python3
"""Stateless numerical checks. No manuscript classification or inferred study design."""
import argparse
import json
import math
import sys
from fractions import Fraction
from pathlib import Path
from statistics import NormalDist


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def finite(s):
    x = float(s)
    require(math.isfinite(x), "expected a finite number")
    return x


def stirling(x):
    # log Gamma(x) minus its leading terms, x >= 10
    z = 1 / (x*x)
    return (1/12 + z*(-1/360 + z*(1/1260 + z*(-1/1680 + z*(1/1188 - z*691/360360))))) / x


def kernel(a, p, q):
    # a * (log(p/q) - (p/q - 1)), stable close to the distribution mode.
    t = (p-q) / q
    if abs(t) > 0.01:
        return a * (math.log(p/q) - t)
    return a*t*t*(-1/2 + t*(1/3 + t*(-1/4 + t*(1/5 + t*(-1/6 + t*(1/7 - t/8))))))


def fraction(start, terms):
    # Modified Lentz algorithm, returning the reciprocal continued fraction.
    def guard(x):
        return x if abs(x) > 1e-290 else math.copysign(1e-290, x)

    c = 1e290
    h = d = 1 / guard(start)
    for num, den in terms:
        d = 1 / guard(den + num*d)
        c = guard(den + num/c)
        step = c*d
        h *= step
        if abs(step-1) <= 2e-15:
            return h
    raise ArithmeticError("continued fraction did not converge")


def beta_weight(a, b, x, y):
    if a > b:
        return beta_weight(b, a, y, x)
    s = a+b
    if b < 10:
        log_b = math.lgamma(a) + math.lgamma(b) - math.lgamma(s)
    elif a < 10:
        # Take the log-Gamma difference before rounding the two large terms.
        log_b = (math.lgamma(a) - a*math.log(b) - (s-.5)*math.log1p(a/b)
                 + a + stirling(b) - stirling(s))
    else:
        return math.exp(kernel(a, x, a/s) + kernel(b, y, b/s)
                        + .5*math.log(a*(b/s)/(2*math.pi))
                        + stirling(s) - stirling(a) - stirling(b))
    return math.exp(a*math.log(x) + b*math.log1p(-x) - log_b
                    if x < .5 else a*math.log1p(-y) + b*math.log(y) - log_b)


def beta_tails(a, b, x, y):
    """Regularized incomplete beta and complement. Supply x and y=1-x separately."""
    if min(x, y) == 0:
        return (0., 1.) if x == 0 else (1., 0.)
    swap = (b+1)*x > (a+1)*y
    if swap:
        a, b, x, y = b, a, y, x

    def terms():
        # Contract consecutive odd/even terms. Evaluate 1+d_odd with y
        # explicitly to preserve small tails even if x rounds to one.
        for m in range(1, 100001):
            k = a+2*m
            prev = (a+(m-1))*(a+b+(m-1))*x/((a+2*(m-1))*(k-1))
            even = m*(b-m)*x/((k-1)*k)
            den = ((a+m)*(2*m+1-b*x+(a+m)*y)+m*(m+1))/(k*(k+1))
            yield prev*even, den+even

    val = beta_weight(a,b,x,y) * fraction((1-b*x+a*y)/(a+1), terms()) / a
    val = min(max(val, 0.), 1.)
    return (1-val, val) if swap else (val, 1-val)


def gamma_tails(a, x):
    if x == 0:
        return 0., 1.
    log_w = (a*math.log(x) - x - math.lgamma(a) if a < 10 else
             kernel(a, x, a) + .5*math.log(a/(2*math.pi)) - stirling(a))
    w = math.exp(log_w)
    if x < a + 1:
        term = total = 1/a
        for k in range(1, 1000001):
            term *= x/(a+k)
            total += term
            if term <= 1e-16*total:
                lower = w*total
                return lower, 1-lower
        raise ArithmeticError("incomplete Gamma did not converge")
    start = x-a+1
    upper = w*fraction(start, ((k*(a-k), start+2*k) for k in range(1, 100001)))
    return 1-upper, upper


def normal_upper(z):
    return .5*math.erfc(z/math.sqrt(2))


def test_stat(dist, value, df=None, df2=None):
    dist = dist.lower()
    require(dist in ("z", "t", "chi2", "f"), "unknown distribution")
    if dist != "z":
        require(df is not None and df > 0, "supply positive --df")
    require(dist != "z" or df is None, "z does not use --df")
    require(dist == "f" or df2 is None, "only F uses --df2")
    require(value >= 0 or dist in ("z", "t"), "chi2 and F cannot be negative")
    if dist == "z":
        lower, upper = normal_upper(-value), normal_upper(value)
        formula = "upper=erfc(z/sqrt(2))/2"
    elif dist == "t":
        u = value*value/df
        tail = beta_tails(df/2, .5, 1/(1+u), (1. if math.isinf(u) else u/(1+u)))[0]/2
        lower, upper = (tail, 1-tail) if value < 0 else (1-tail, tail)
        formula = "two_sided=I_{df/(df+t^2)}(df/2,1/2)"
    elif dist == "chi2":
        lower, upper = gamma_tails(df/2, value/2)
        formula = "upper=Q(df/2,chi2/2)"
    else:
        require(df2 is not None and df2 > 0, "supply positive --df2")
        u = value*df/df2
        lower, upper = beta_tails(df/2, df2/2, (1. if math.isinf(u) else u/(1+u)), 1/(1+u))
        formula = "lower=I_{F*df/(df2+F*df)}(df/2,df2/2)"
    return dict(lower=lower, upper=upper, two_sided=2*min(lower, upper), formula=formula,
                assumptions="Central null. Equal-tail two_sided=2*min(lower,upper). "
                            "Typically use upper for chi2/F omnibus tests. Extreme tails may round to 0.")


def two_by_two(a, b, c, d):
    r, s, k, n = a+b, c+d, a+c, a+b+c+d
    require(min(a, b, c, d) >= 0 and min(r, s) > 0, "nonnegative counts, nonempty rows required")
    require(n <= 200000, "exact enumeration supports total N <= 200000")
    lo, hi = max(0, k-s), min(r, k)
    obs = math.comb(r, a)*math.comb(s, c)
    w = math.comb(r, lo)*math.comb(s, k-lo)
    total = small = left = right = 0
    logs = []
    for i in range(lo, hi+1):
        total += w
        if w <= obs:
            small += w
        if i <= a:
            left += w
        if i >= a:
            right += w
        logs.append(math.log(w))
        w = w*(r-i)*(k-i)//((i+1)*(s-k+i+1))

    def bound(is_lower):
        # Invert inclusive noncentral hypergeometric tails on log(OR).
        if is_lower and a == lo:
            return 0.
        if not is_lower and a == hi:
            return None
        low, high = -64., 64.
        for _ in range(60):
            mid = (low+high)/2
            v = [p + j*mid for j, p in enumerate(logs)]
            mx = max(v)
            probs = [math.exp(t-mx) for t in v]
            tail = probs[a-lo:] if is_lower else probs[:a-lo+1]
            if (math.fsum(tail) < .025*math.fsum(probs)) == is_lower:
                low = mid
            else:
                high = mid
        return math.exp(mid)

    def chisq(delta):
        if k == 0 or k == n:
            return None, None
        x = n*delta**2/(r*s*k*(n-k))
        return x, math.erfc(math.sqrt(x/2))

    chi, p = chisq(abs(a*d-b*c))
    yates, yp = chisq(max(0, abs(a*d-b*c)-n/2))
    odds = a*d/(b*c) if b*c else None
    ci = None
    if min(a, b, c, d):
        f = math.exp(NormalDist().inv_cdf(.975)*math.sqrt(1/a+1/b+1/c+1/d))
        ci = [odds/f, odds*f]
    return dict(fisher_two_sided=small/total, fisher_less=left/total,
                fisher_greater=right/total, fisher_double_min=min(1., 2*min(left, right)/total),
                pearson_chi2=chi, pearson_p=p, yates_chi2=yates, yates_p=yp,
                odds_ratio=odds, woolf_ci95=ci, exact_or_ci95=[bound(True), bound(False)],
                rd=a/r-c/s, rr=a*s/(r*c) if c else None,
                formula="Fisher weights C(a+b,i)C(c+d,a+c-i), fixed margins. two_sided sums "
                        "weights <= observed (minimum likelihood), double_min doubles smaller "
                        "inclusive tail capped at 1. Pearson N*|ad-bc|^2/product(margins), df=1. "
                        "Yates subtracts N/2 from |ad-bc| with floor zero. OR=ad/bc. "
                        "Woolf SE(log OR)=sqrt(sum(1/cell)), exact CI by equal-tail inversion.",
                assumptions="Independent rows [event,other]. RD=difference and RR=ratio of risks "
                            "(row 1 vs 2). less/greater refer to a. Chi-square p asymptotic. "
                            "No pseudocount. null=undefined/infinite, incl. unbounded exact upper.")


def adjust(values):
    n = len(values)
    require(n and all(0 <= v <= 1 for v in values), "supply family of p values in [0,1]")
    order = sorted(range(n), key=values.__getitem__)
    holm, bh = [0.]*n, [1.]*n
    top, bottom = 0., 1.
    for i, j in enumerate(order):
        top = holm[j] = min(1., max(top, values[j]*(n-i)))
        k = order[n-1-i]
        bottom = bh[k] = min(bottom, values[k]*n/(n-i))
    return dict(bonferroni=[min(1., p*n) for p in values], holm=holm, bh=bh,
                formula="Ascending rank i=1..m. Bonferroni m*p, Holm running max (m+1-i)*p, "
                        "Benjamini-Hochberg reverse running min m*p/i. All clipped to 1.",
                assumptions="Complete family, original order. Bonferroni and Holm target FWER. "
                            "BH targets FDR under independence or suitable positive dependence.")


def ci_check(estimate, low, high, scale="linear", level=.95, null=None):
    require(low < high and 0 < level < 1, "need low < high and 0 < level < 1")
    if null is None:
        null = 1 if scale == "log" else 0
    if scale == "log":
        require(min(estimate, low, high, null) > 0, "log scale requires positive values")
        l, x, h, ref = map(math.log, (low, estimate, high, null))
    else:
        l, x, h, ref = low, estimate, high, null
    inside = low <= estimate <= high
    se = (h-l)/(-2*NormalDist().inv_cdf((1-level)/2))
    z = (x-ref)/se if inside else None
    return dict(inside=inside, null_value=null, midpoint_offset=x-(l+h)/2,
                relative_asymmetry=(2*x-l-h)/(h-l), se_approx=se, z_approx=z,
                p_two_sided_approx=2*normal_upper(abs(z)) if inside else None,
                formula="On chosen scale: midpoint_offset=estimate-midpoint, relative_asymmetry="
                        "offset/halfwidth, SE=halfwidth/z_critical, z=(estimate-null)/SE.",
                assumptions="Approximate symmetric normal Wald interval only. Asymmetry near 0 "
                            "supports symmetry. Consider rounding, profile or bootstrap CIs. "
                            "z and p suppressed for out-of-range estimates.")


def prop_check(numerator, denominator, reported, digits=2):
    require(0 <= numerator <= denominator and denominator > 0, "need 0 <= numerator <= denominator > 0")
    require(0 <= digits <= 20, "digits must be 0..20")
    value = Fraction(str(reported))
    actual = Fraction(100*numerator, denominator)
    unit = 10**digits
    half = Fraction(1, 2*unit)
    require(0 <= value <= 100 and (value*unit).denominator == 1, "invalid percent at stated precision")
    return dict(percent=float(actual), compatible=abs(value-actual) <= half,
                rounding_tie=abs(value-actual) == half, interval=[float(value-half), float(value+half)],
                formula="percent=100*numerator/denominator. interval=reported +/- 0.5*10^(-digits).",
                assumptions="Unweighted counts. Exact rational comparison. Both nearest-rounding "
                            "ties accepted pending confirmation of tie rule.")


def flow_check(screened, enrolled, analyzed, excluded=0, lost=0, groups=None, design="unknown", df=None):
    require(min([screened, enrolled, analyzed, excluded, lost] + (groups or [])) >= 0,
            "negative counts")
    expected = None
    if design == "paired":
        expected = analyzed-1
    if design == "pooled":
        expected = analyzed-(len(groups) if groups else 2)
    return dict(screened_not_enrolled=screened-enrolled, entry_ok=screened >= enrolled,
                analyzed_expected=enrolled-excluded-lost, flow_ok=analyzed == enrolled-excluded-lost,
                group_sum=sum(groups) if groups else None,
                groups_ok=sum(groups) == analyzed if groups else None, df_expected=expected,
                df_ok=None if expected is None or df is None else df == expected and expected > 0,
                formula="analyzed=enrolled-excluded-lost=sum(groups). paired df=n-1, "
                        "pooled residual df=n-k (k=number of groups, defaults to 2).",
                assumptions="Disjoint post-entry losses and exclusions. Groups partition analyzed. "
                            "n counts independent units or complete pairs. No automatic Welch, "
                            "cluster or mixed-model df inference. null=not checked.")


def power(design, effect=None, p1=None, p2=None, n=None, target=.8, alpha=.05, sides=2, approx="normal"):
    require(0 < alpha < target < 1 and (n is None or n >= 2), "need 0 < alpha < target < 1 and n >= 2")
    require(alpha/sides > 0, "tail probability underflow")
    if design == "proportions":
        require(effect is None and approx == "normal" and p1 is not None and p2 is not None
                and 0 < p1 < 1 and 0 < p2 < 1 and p1 != p2, "need distinct p1,p2 in (0,1), normal only")
        mean = (p1+p2)/2
        sd0 = math.sqrt(2*mean*(1-mean))
        sd1 = math.sqrt(p1*(1-p1)+p2*(1-p2))
        delta = abs(p1-p2)
    else:
        require(effect and p1 is None and p2 is None, "supply nonzero standardized --effect only")
        sd0 = sd1 = 1 if design == "paired" else math.sqrt(2)
        delta = abs(effect)

    def at(size):
        crit = -NormalDist().inv_cdf(alpha/sides)
        if approx == "t":
            df = (1 if design == "paired" else 2)*(size-1)
            low, high = 0., 1.
            while test_stat("t", high, df)["upper"] > alpha/sides:
                high *= 2
            for _ in range(48):
                mid = (low+high)/2
                if test_stat("t", mid, df)["upper"] > alpha/sides:
                    low = mid
                else:
                    high = mid
            crit = high
        mu = delta*math.sqrt(size)
        return (normal_upper((crit*sd0-mu)/sd1)
                + (sides-1)*normal_upper((crit*sd0+mu)/sd1))

    lo, hi = 1, 2
    while at(hi) < target:
        lo, hi = hi, 2*hi
        require(hi <= 2**40, "sample size beyond approximation range")
    while hi-lo > 1:
        mid = (lo+hi)//2
        if at(mid) >= target:
            hi = mid
        else:
            lo = mid
    return dict(n_required=hi, power_required_n=at(hi), power_at_n=at(n) if n else None,
                unit="pairs" if design == "paired" else "per group",
                formula="Normal alternative mean |delta|*sqrt(n), SD s1, cutoffs +/-critical*s0. "
                        "s0=s1=sqrt(2) for standardized means or 1 for paired differences. "
                        "Proportions: delta=p1-p2, pooled null and unpooled alternative SD.",
                assumptions="Equal allocation. Minimum n>=2, no attrition, clustering or continuity "
                            "correction. One-sided toward assumed effect. t option changes only "
                            "critical value (df=2n-2 or n-1), not exact noncentral t. "
                            "null power_at_n means --n omitted.")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message + " (see --help)")


def parser():
    root = Parser(description=__doc__, allow_abbrev=False, epilog=(
        'Use COMMAND --help for inputs and output meanings. Each JSON record includes '
        'inputs (effective arguments), formula and assumptions. Batch alias: --batch FILE. '
        'Example: python3 /skills/weekly-skill/scripts/stat_calc.py test-stat t 2.14 --df 14.37'))
    commands = root.add_subparsers(required=True, dest="command")

    def tool(name, func, title, description):
        p = commands.add_parser(name, help=title, description=description, allow_abbrev=False)
        p.set_defaults(func=func)
        p.add_argument("--source", help="optional source location copied verbatim to inputs")
        return p

    p = tool("two-by-two", two_by_two, "Fisher, Pearson, Yates, OR, RD, RR",
             "Rows [a events,b other] and [c events,d other], N<=200000. Fisher: two_sided "
             "by probability order, double_min by doubling smaller tail, less/greater for a. "
             "Pearson (uncorrected) and Yates (corrected) chi2 and upper p. Row 1 vs 2 "
             "odds_ratio with 95% Woolf and exact conditional CIs, risk difference rd and "
             "risk ratio rr. null for undefined/infinite quantities.")
    for key in "abcd":
        p.add_argument(key, type=int)

    p = tool("test-stat", test_stat, "central null tail probabilities",
             "lower=P(X<=value), upper=P(X>=value), two_sided=twice smaller tail. "
             "Usually use upper for omnibus chi2 and F. All df positive, fractional allowed.")
    p.add_argument("dist", choices=["z", "t", "chi2", "F", "f"])
    p.add_argument("value", type=finite, help="observed statistic (signed for z and t)")
    p.add_argument("--df", type=finite, help="t, chi2 or numerator F degrees of freedom")
    p.add_argument("--df2", type=finite, help="denominator F degrees of freedom")

    p = tool("adjust", adjust, "one multiplicity family",
             "Return bonferroni and holm FWER adjustments and bh FDR adjustment in input order.")
    p.add_argument("values", nargs="+", type=finite, help="all raw p values in family")

    p = tool("ci-check", ci_check, "estimate and confidence interval",
             "inside tests inclusion. midpoint_offset and relative_asymmetry (offset / "
             "halfwidth) use chosen scale. se, z and two-sided p assume a symmetric Wald "
             "interval. null z/p if estimate outside. Do not infer method from symmetry.")
    for key in ("estimate", "low", "high"):
        p.add_argument(key, type=finite, help="original scale, even with --scale log")
    p.add_argument("--level", type=finite, default=.95, help="confidence level (default .95)")
    p.add_argument("--scale", choices=["linear", "log"], default="linear", help="use log for OR/HR")
    p.add_argument("--null", type=finite, help="reference (default 0 linear or 1 log)")

    p = tool("prop-check", prop_check, "count and rounded percentage",
             "percent from counts, interval around reported percentage, compatible flag "
             "including either rounding_tie. Unweighted counts only.")
    p.add_argument("numerator", type=int)
    p.add_argument("denominator", type=int)
    p.add_argument("reported", help="percent such as 1.23 (omit % sign)")
    p.add_argument("--digits", default=2, type=int, help="displayed decimals, 0..20 (default 2)")

    p = tool("flow-check", flow_check, "population accounting and simple df checks",
             "entry_ok: screened >= enrolled. flow_ok: analyzed=enrolled-excluded-lost. "
             "groups_ok: disjoint groups sum to analyzed. df_ok compares df_expected. "
             "null indicates unavailable check.")
    p.add_argument("--screened", required=True, type=int)
    p.add_argument("--enrolled", "--randomized", required=True, type=int)
    p.add_argument("--analyzed", required=True, type=int, help="independent units or complete pairs")
    for key in ("excluded", "lost"):
        p.add_argument("--"+key, type=int, default=0, help="post-entry only, disjoint (default 0)")
    p.add_argument("--groups", nargs="+", type=int, help="partition of analyzed")
    p.add_argument("--df", type=finite, help="reported degrees of freedom")
    p.add_argument("--design", choices=["unknown", "paired", "pooled"], default="unknown",
                   help="default unknown skips df. paired n-1. pooled n-groups (default two groups)")

    p = tool("power", power, "normal approximation with optional t cutoff",
             "Equal allocation. n_required is minimum >=2 meeting target, power_required_n "
             "its power, power_at_n for supplied n or null. Unit is per group or complete "
             "pairs. No attrition, clustering, or continuity correction.")
    p.add_argument("design", choices=["means", "proportions", "paired"])
    p.add_argument("--effect", type=finite, help="mean difference / common SD or paired difference / SD of differences")
    for key in ("p1", "p2"):
        p.add_argument("--"+key, type=finite, help="proportions design only (0..1 exclusive)")
    p.add_argument("--n", type=int, help="actual sample size per group or pairs")
    p.add_argument("--alpha", type=finite, default=.05, help="significance level (default .05)")
    p.add_argument("--target", type=finite, default=.8, help="desired power (default .8)")
    p.add_argument("--sides", type=int, choices=[1, 2], default=2, help="default two, one toward effect")
    p.add_argument("--approx", choices=["normal", "t"], default="normal",
                   help="t cutoff for means/paired only, still normal under alternative")

    batch = commands.add_parser("batch", help="JSON array of argument arrays, alias --batch",
                                description='Example JSON: [["test-stat","z",2.3],["adjust",0.02,0.4]]. '
                                'Rows evaluated independently. Output array in input order, '
                                'invalid rows have error and row number. Exit 1 for any error.')
    batch.add_argument("file", help="UTF-8 JSON file or - for stdin")
    batch.add_argument("--out", type=Path, help="also write JSON, e.g. /app/work/stat_calculations.json")
    return root


def compute(args):
    inputs = vars(args).copy()
    func = inputs.pop("func")
    params = {k: v for k, v in inputs.items() if k not in ("command", "source")}
    result = dict(inputs=inputs, **func(**params))
    json.dumps(result, allow_nan=False)
    return result


def run(argv):
    root = parser()
    if argv[:1] == ["--batch"]:
        argv = ["batch"] + argv[1:]
    args = root.parse_args(argv)
    if args.command != "batch":
        return compute(args), 0
    raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8-sig")
    rows = json.loads(raw, parse_float=str)
    require(isinstance(rows, list), "batch requires an array")
    results = []
    for i, row in enumerate(rows, 1):
        try:
            require(isinstance(row, list) and row and row[0] != "batch"
                    and all(type(x) in (str, int) and x not in ("-h", "--help") for x in row),
                    "expected a non-batch command array of strings or numbers")
            results.append(compute(root.parse_args([str(x) for x in row])))
        except (ValueError, ArithmeticError) as e:
            results.append(dict(row=i, error=str(e)))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return results, int(any("error" in r for r in results))


if __name__ == "__main__":
    try:
        payload, code = run(sys.argv[1:])
    except (ValueError, ArithmeticError, OSError) as exc:
        payload, code = {"error": str(exc)}, 1
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.exit(code)
