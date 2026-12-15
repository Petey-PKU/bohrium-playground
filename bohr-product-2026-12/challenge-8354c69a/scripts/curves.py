"""One physical pass per trace, one trace in memory at a time. MATLAB is data."""
import ast
import csv
import math
import operator
import re
from array import array
from collections import Counter, defaultdict
from statistics import median

from materials import cite, numeric

_RESPONSE = r"(?i)\b(?:load|force|stress|kraft|载荷|荷载|负荷|力|应力|试验力)\b"
_X = r"(?i)\b(?:displacement|deflection|extension|strain|deformation|travel|position|位移|挠度|应变|横梁位移)\b"
_TIME = r"(?i)\b(?:time|seconds?|时间)\b"
_ID = r"(?i)^\s*(?:specimen|sample|trace|试样|样本|样品)(?:[ _-]*(?:id|number|no\.?|name|编号))?\s*[:=,;\t]\s*([^,;\t]+)"
_UNIT = r"(?i)(?<![a-z])(?:kN|mN|N|lbf|kgf|Pa|kPa|MPa|GPa|psi|mm|cm|μm|µm|m|sec|ms|s|%|牛顿)(?![a-z])"


def _norm(text):
    return re.sub(r"[\W_]", "", str(text).casefold())


def _select(names, pattern):
    return [i for i, name in enumerate(names) if re.search(pattern, name.replace("_", " "))]


def _header(src):
    sid, preamble, refs = None, {}, {}
    for line_no, raw in enumerate(src, 1):
        raw = raw.rstrip("\r\n")
        match = re.match(_ID, raw.replace('"', ""))
        if match:
            sid = match[1].strip(' "')
            refs["specimen"] = line_no, raw
        key, sep, value = raw.partition(":")
        if sep and key:
            preamble[key.strip()] = value.strip()
            if _norm(key) in ("loadcell", "loadcellrating", "loadcellcapacity"):
                refs["load_cell"] = line_no, raw
        if not re.search(_RESPONSE, raw.replace("_", " ")):
            continue
        delim = max(",\t;|", key=raw.count)
        names = next(csv.reader([raw], delimiter=delim)) if delim in raw else raw.split()
        y = _select(names, _RESPONSE)
        x = (_select(names, r"(?i)\b(?:displacement|deflection|位移|挠度|横梁位移)\b")
             or _select(names, _X) or _select(names, _TIME))
        if x and y and x[0] != y[0] and not any(
                re.search(r"(?i)specimen|sample[ _]?id|reported|batch|group", n) for n in names):
            return (line_no, raw, delim if delim in raw else None, [s.strip() for s in names],
                    x, y, sid, preamble, refs)
    return None


def is_trace(path):
    if path.suffix.lower() not in (".csv", ".tsv", ".txt", ".dat", ".asc"):
        return False
    try:
        with path.open(encoding="utf-8-sig") as src:
            return _header(src) is not None
    except (OSError, UnicodeError, csv.Error):
        return False


def _ev(name, coord, quote):
    return dict(source_file=name, original_coordinate=coord, quote_or_value=quote)


def _unit(text):
    m = re.search(_UNIT, text)
    if not m:
        return "unknown"
    u = m[0]
    return {"n": "N", "kn": "kN", "mn": "mN", "mpa": "MPa", "牛顿": "N"}.get(u.lower(), u)


def _read(path, name, limits):
    with path.open(encoding="utf-8-sig") as src:
        hrow, header, delim, names, xs, ys, sid, meta, refs = _header(src)
        if len(xs) != 1 or len(ys) != 1:
            raise ValueError("multiple possible axes, select one explicitly in the source export")
        xi, yi = xs[0], ys[0]
        values = array("d")
        refs["header"] = (hrow, header)
        transitions = {}
        bad, reversals, ties = [], 0, 0
        area = largest_jump = 0.0
        peak = -math.inf
        minimum = math.inf
        for n, raw in enumerate(src, hrow + 1):
            raw = raw.rstrip("\r\n")
            if not raw.strip():
                continue
            row = (next(csv.reader([raw], delimiter=delim)) if '"' in raw and delim
                   else raw.split(delim))
            try:
                if delim in (";", "\t"):
                    x, y = float(row[xi].replace(",", ".")), float(row[yi].replace(",", "."))
                else:
                    x, y = float(row[xi]), float(row[yi])
                if not (math.isfinite(x) and math.isfinite(y)):
                    raise ValueError
            except (IndexError, ValueError):
                if (not values and len(row) == len(names) and all(numeric(row[j]) is None for j in (xi, yi))
                        and any(re.search(_UNIT, row[j]) for j in (xi, yi))):
                    names = [(s + " " + u.strip()).strip() for s, u in zip(names, row)]
                    refs["units"] = (n, raw)
                else:
                    bad.append(n)
                continue
            if not values:
                x0 = x
                refs["start"] = (n, raw)
            else:
                area += (x - prev_x) * (prev_y + y) * .5
                if x < prev_x:
                    reversals += 1
                    refs.setdefault("reversal", (n, raw))
                jump = abs(y-prev_y)
                if jump > largest_jump:
                    largest_jump = jump
                    refs["jump"] = (n, raw)
            point = (n, raw)
            if y > peak:
                peak, px, ties, idx = y, x, 1, len(values)
                refs["peak"] = point
                pre = refs.get("end")
                transitions.clear()
                runs = 1
            elif y == peak:
                ties += 1
                if prev_y < peak:
                    # Separate returns to the maximum are not one continuous plateau.
                    transitions[f"last_peak_{runs}"] = last_peak
                    transitions[f"post_offset_{runs}"] = post
                    runs += 1
                    transitions[f"pre_onset_{runs}"] = refs["end"]
                    transitions[f"onset_{runs}"] = point
            if y == peak:
                last_peak, last_x, post = point, x, None
            elif prev_y == peak:
                post = point
                post_value = y
            if y < minimum:
                minimum = y
                refs["minimum"] = (n, raw)
            values.append(y)
            prev_x, prev_y = x, y
            refs["end"] = point
    if not values:
        raise ValueError("no finite paired observations")
    unit = _unit(names[yi])
    if unit == "unknown":
        limits.append("Missing response unit on one or more traces. Compare only on the recorded scale.")
    if _select([names[xi]], _TIME):
        limits.append("Time-only axis on one or more traces. Area is response × time and cannot represent mechanical work.")
    if peak < abs(minimum):
        limits.append(f"{name} negative-dominant. Check compression sign before using maximum as failure load.")
    if ties > 1 and peak > minimum:
        if pre:
            refs["pre_onset"] = pre
        refs.update(transitions, last_peak=last_peak)
        if post:
            refs["post_offset"] = post
    evidence = {k: _ev(name, "row:" + str(r), q) for k, (r, q) in refs.items()}
    record = dict(source_file=name, specimen_id=sid or path.stem, preamble=meta,
                  id_source="preamble" if "specimen" in refs else "filename",
                  header_row=hrow, x_header=names[xi], response_header=names[yi],
                  response_column=yi+1, x_column=xi+1, unit=unit, x_unit=_unit(names[xi]),
                  point_count=len(values), invalid_rows=bad, start_row=refs["start"][0],
                  end_row=refs["end"][0], x_start=x0, x_end=prev_x,
                  initial=values[0], minimum=minimum, peak=peak, peak_row=refs["peak"][0],
                  peak_x=px, peak_index_zero_based=idx, equal_peak_count=ties,
                  final=prev_y, post_peak_drop=peak-prev_y, axis_decreases=reversals,
                  max_abs_step=largest_jump, area_trapezoids=area if not bad else None,
                  evidence=evidence, flags=[], formula_check="unverified", processed_peak=None)
    if ties > 1 and peak > minimum:
        record.update(peak_run_count=runs, last_peak_row=last_peak[0], last_peak_x=last_x,
                      pre_onset=values[idx-1] if pre else None, post_offset=post_value if post else None)
    return record, values


# The parser records all assignments. Only an allowlist of numeric operations can be replayed.
_OP = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Pow: math.pow}


def _vector(x):
    return isinstance(x, array)


def _binary(fn, a, b):
    if _vector(a) and _vector(b):
        if len(a) != len(b):
            raise ValueError("incompatible dimensions")
        return array("d", map(fn, a, b))
    if _vector(a):
        return array("d", (fn(v, b) for v in a))
    if _vector(b):
        return array("d", (fn(a, v) for v in b))
    return fn(a, b)


def _moving(x, w):
    if not _vector(x) or w != int(w) or w < 1:
        raise ValueError("movmean expects a vector and a positive integer")
    w = int(w)
    totals = array("d", [0])
    for v in x:
        totals.append(totals[-1] + v)
    out = array("d")
    for i in range(len(x)):
        left, right = max(0, i - w//2), min(len(x), i + (w+1)//2)
        out.append((totals[right] - totals[left]) / (right - left))
    return out


def _formula(expr, env, colno, values):
    expr = re.sub(r"\.(?=[*/^])", "", expr).replace("^", "**")
    expr = re.sub(r"\b\w+\(\s*:\s*,\s*(\w+)\s*\)", r"column(\1)", expr)
    expr = re.sub(r"\b\w+\(\s*1\s*:\s*(\w+)\s*,\s*(\w+)\s*\)", r"prefix(column(\2),\1)", expr)
    expr = re.sub(r"\b(\w+)\(\s*1\s*:\s*(\w+)\s*\)", r"prefix(\1,\2)", expr)
    expr = re.sub(r"\b(\w+)\(\s*:\s*\)", r"\1", expr)
    expr = re.sub(r"\b\w+\.(Load|Force|Stress)\b", r"\1", expr)
    expr = re.sub(r"""smoothdata\(\s*(\w+)\s*,\s*['"]movmean['"]\s*,""", r"movmean(\1,", expr)

    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)
        if isinstance(node, ast.Name):
            return env[node.id]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return _binary(operator.mul, -1., visit(node.operand))
        if isinstance(node, ast.BinOp):
            return _binary(_OP[type(node.op)], visit(node.left), visit(node.right))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            func = node.func.id
            args = [visit(arg) for arg in node.args]
            if func == "column" and args == [colno] and values is not None:
                return values
            if func == "prefix" and len(args) == 2:
                x, k = args
                if 0 < k <= len(x) and k == int(k):
                    return x[:int(k)]
            if func == "movmean" and len(args) == 2:
                return _moving(*args)
            if len(args) == 1:
                x = args[0]
                if func in env and _vector(env[func]) and 1 <= x <= len(env[func]) and x == int(x):
                    return env[func][int(x)-1]
                if func == "abs":
                    return array("d", map(abs, x)) if _vector(x) else abs(x)
                if _vector(x):
                    return {"max": max, "min": min, "mean": lambda v: math.fsum(v)/len(v),
                            "median": median}[func](x)
        raise ValueError("outside scalar/vector grammar")

    answer = visit(ast.parse(expr, mode="eval").body)
    if not _vector(answer) and not math.isfinite(answer):
        raise ValueError("nonfinite scalar")
    return answer


def _replay(script, colno=None, values=None, response=""):
    env = {}
    if values is not None:
        key = _select([response], _RESPONSE)
        if key:
            word = re.search(_RESPONSE, response.replace("_", " "))[0]
            env.update({word: values, word.lower(): values, word.title(): values})
    outputs, unresolved = {}, []
    for f in script["formulas"]:
        lhs = f["name"]
        try:
            result = _formula(f["expression"], env, colno, values)
            env[lhs] = result
            if _vector(result):
                outputs.pop(lhs, None)
            else:
                outputs[lhs] = result
        except (ValueError, ArithmeticError, TypeError, KeyError, IndexError, SyntaxError, RecursionError):
            env.pop(lhs, None)
            outputs.pop(lhs, None)
            unresolved.append(f["line"])
    return outputs, unresolved


def _script(path, name, evidence):
    script = dict(source_file=name, formulas=[], conditions=[], control_flow=[])
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        code = line.split("%", 1)[0].strip()
        if not code:
            continue
        ev = _ev(name, f"line:{n}", line)
        evidence.append(ev)
        if re.match(r"^(?:if|elseif|switch|for|while|try|parfor)\b", code):
            script["control_flow"].append(n)
        if re.search(r"[<>]|==|~=", code):
            script["conditions"].append(ev)
        for statement in code.split(";"):
            m = re.match(r"\s*(?:\[\s*(\w+),[^\]]+\]|(\w+))\s*=(?!=)\s*(.+)", statement)
            if not m:
                continue
            lhs, expr = m[1] or m[2], m[3].strip()
            roles = [role for role, pat in (
                ("baseline", r"baseline|offset|tare|mean\(|median\(|zero"),
                ("filter", r"smooth|filter|movmean|filtfilt|butter|sgolay"),
                ("peak", r"max\(|peak|fmax"), ("threshold", r"lim|threshold|cutoff|cell|clip|sat|[<>]"),
                ("scale", r"scale|convert|\*|/"), ("channel", r":\s*,\s*\d+")
            ) if re.search(pat, lhs+" "+expr, re.I)]
            script["formulas"].append(dict(line=n, name=lhs, expression=expr, roles=roles))
    script["constants"] = _replay(script)[0]
    return script


_IDS = ("specimenid", "sampleid", "specimen", "sample", "specimennumber", "sampleno",
        "specimenno", "samplenumber", "couponid", "试样编号", "样品编号", "试样", "样本编号", "traceid", "id")
_FILES = ("tracefile", "filename", "tracefilename", "file", "rawfile", "trace", "文件名", "rawfilename")
_GROUP = ("group", "stratum", "treatment", "condition", "material", "batch", "cohort", "组别", "批次")
_FORCE = {"N": 1, "kN": 1000, "mN": .001}


def _metadata(tables, case, evidence, identifiers):
    indexed = defaultdict(list)
    for t in tables:
        headers = t["headers"]
        keys = [_norm(h) for h in headers]

        def first(aliases):
            return next((keys.index(k) for k in aliases if k in keys), None)

        sid, file_col = first(_IDS), first(_FILES)
        if sid is None and file_col is None:
            continue
        chosen = case.get("stratify_by") or case.get("group_by")
        groups = ([first([_norm(s)]) for s in (chosen if isinstance(chosen, list) else [chosen])]
                  if chosen else [first(_GROUP)])
        peak = next((j for j, k in enumerate(keys) if re.search(r"peak|fmax|maxload|maxforce|峰值|最大载荷", k)), None)
        if (file_col is None and peak is None and keys[sid] in ("sample", "sampleid", "id")
                and not any(row[sid].strip().casefold() in identifiers for _, row in t["rows"])):
            # An independent assay table can have its own sample IDs.
            continue
        for n, row in t["rows"]:
            specimen = row[sid].strip() if sid is not None else ""
            file = row[file_col].strip().replace("\\", "/") if file_col is not None else ""
            if not (specimen or file):
                continue
            g = [row[j].strip() for j in groups if j is not None and row[j].strip()]
            cells = [cite(t, n, j, val) for j, val in enumerate(row) if val.strip()]
            evidence.extend(cells)
            entry = dict(source_file=t["source_file"], sheet=t["sheet"], row=n,
                         specimen_id=specimen, trace_file=file, group=" / ".join(g) if len(g) == len(groups) else "",
                         metadata=dict(zip(headers, row)), evidence=cells)
            if peak is not None:
                entry.update(reported_peak=numeric(row[peak]), peak_header=headers[peak],
                             reported_unit=_unit(headers[peak]), peak_evidence=cite(t, n, peak, row[peak]))
            for token in sorted({specimen.casefold(), file.casefold()} - {""}):
                indexed[token].append(entry)
    return indexed


def _join(tr, path, index, duplicates, used, limits):
    name, sid = tr["source_file"], tr["specimen_id"]
    tokens = {s.casefold() for s in (name, path.name, path.stem, sid)}
    found = {id(e): e for token in sorted(tokens) for e in index.get(token, [])}
    used.update(found)
    matches = sorted(found.values(), key=lambda e: (e["source_file"], e["sheet"], e["row"]))
    status = "matched" if matches else "missing" if index else "no_workbook"
    reasons = []
    if duplicates[sid.casefold()] > 1:
        reasons.append("duplicate trace ID")
        status = "ambiguous"
    if len(matches) > 1:
        reasons.append("one trace to multiple metadata rows")
        status = "ambiguous"
        fields = {k for e in matches for k in e["metadata"]}
        differing = sorted(k for k in fields if len({e["metadata"][k] for e in matches if k in e["metadata"]}) > 1)
        if differing:
            status = "conflict"
            reasons.append("conflicting " + ", ".join(differing))
    for e in matches:
        if ((e["specimen_id"] and e["specimen_id"].casefold() not in tokens)
                or (e["trace_file"] and e["trace_file"].casefold() not in tokens)
                or (e["specimen_id"] and e["specimen_id"].casefold() != sid.casefold()
                    and tr["id_source"] == "preamble")):
            status = "conflict"
            reasons.append("workbook identity disagrees with trace")
    groups = {m["group"] for m in matches}
    group = next(iter(groups)) if len(groups) == 1 else ""
    if "workbook identity disagrees with trace" in reasons or duplicates[sid.casefold()] > 1:
        group = ""
    tr.update(join_status=status, group=group or ("unstratified" if status in ("matched", "no_workbook") else "unresolved"))
    if status not in ("matched", "no_workbook"):
        detail = " ".join(reasons)
        if group:
            detail += f". Only the consensus stratum {group} is used. Hold row-specific comparisons"
        limits.append(f"{name} metadata {status}. {detail or 'No matching ID'}. Verify the run sheet before attribution.")
    return dict(source_file=name, specimen_id=sid, status=status, matches=matches, reasons=reasons, group=tr["group"])


def _audit(tr, ys, scripts, join, limits):
    name = tr["source_file"]
    trials = tr["formula_audit"] = []
    for script in scripts:
        out, unresolved = _replay(script, tr["response_column"], ys, tr["response_header"])
        outputs = [f for f in script["formulas"] if "peak" in f["roles"]
                   and f["name"] not in script["constants"] and "threshold" not in f["roles"]]
        peak = outputs[-1] if outputs else None
        value = out.get(peak["name"]) if peak else None
        if script["control_flow"] or tr["invalid_rows"]:
            value = None
        read_columns = sorted({int(col) for f in script["formulas"] for col in re.findall(
            r":\s*,\s*(\d+)\s*\)", f["expression"])})
        if value is None and read_columns and tr["response_column"] not in read_columns:
            limits.append(f"{name} response column {tr['response_column']} absent from numeric selectors "
                          f"{read_columns} in {script['source_file']}. Check channel order.")
        trials.append(dict(source_file=script["source_file"], scalars=out, unresolved_lines=unresolved,
                           selected_columns=read_columns,
                           peak_variable=peak["name"] if peak else None, line=peak["line"] if peak else None,
                           processed_peak=value))
    if len(trials) == 1:
        tr["processed_peak"] = trials[0]["processed_peak"]
    if join["status"] != "matched":
        return
    meta = join["matches"][0]
    reported = meta.get("reported_peak")
    if reported is None:
        return
    unit, reported_unit = tr["unit"], meta["reported_unit"]
    raw = tr["peak"]
    if unit != reported_unit:
        if unit in _FORCE and reported_unit in _FORCE:
            raw *= _FORCE[unit] / _FORCE[reported_unit]
        elif "unknown" not in (unit, reported_unit):
            raw = None
        else:
            limits.append(name + " raw/workbook units incomplete. Numeric agreement alone cannot verify conversion.")
    tr.update(reported_peak=reported, reported_unit=reported_unit, reported_at=meta["peak_evidence"],
              converted_raw_peak=raw, raw_minus_reported=raw-reported if raw is not None else None)
    if not scripts or tr["processed_peak"] is None:
        if raw is not None and not math.isclose(raw, reported, rel_tol=1e-6, abs_tol=1e-8):
            limits.append(f"{name} raw peak {raw:.10g} differs from register {reported:.10g}. Confirm the processing chain.")
        return
    expected = tr["processed_peak"]
    target_unit = _unit(trials[0]["peak_variable"])
    # A named MATLAB output unit can be converted independently of the raw channel.
    if target_unit in _FORCE and reported_unit in _FORCE:
        expected *= _FORCE[target_unit] / _FORCE[reported_unit]
    elif target_unit != "unknown" and reported_unit != "unknown" and target_unit != reported_unit:
        limits.append(name + " MATLAB and workbook peak dimensions differ.")
        return
    tr.update(expected_in_report_scale=expected, formula_minus_reported=expected-reported,
              formula_check="match" if math.isclose(expected, reported, rel_tol=1e-6, abs_tol=1e-8) else "mismatch")


def _stats(values):
    center = median(values)
    return center, median(abs(v-center) for v in values)


def _cohort(traces):
    peaks = [t["peak"] for t in traces]
    starts = [t["initial"] for t in traces]
    center, mad = _stats(peaks)
    initial, zero_mad = _stats(starts)
    return dict(n=len(peaks), median=center, mad=mad, initial_median=initial, initial_mad=zero_mad,
                count_median=median(t["point_count"] for t in traces),
                members=[t["source_file"] for t in traces])


def _detect(t, stats, case, scripts):
    """Shape checks and robust cohort screens are triage, never automatic rejection."""
    n, pk, start, lo = t["point_count"], t["peak"], t["initial"], t["minimum"]
    span = pk-lo
    center, mad = stats["median"], stats["mad"]
    initial, zero_mad = stats["initial_median"], stats["initial_mad"]
    comparable = stats["n"] >= 4 and t["group"] != "unresolved"
    # Timing and zero checks can still be useful for unresolved identities, but
    # never convert such a provisional acquisition screen into a strength test.
    acquisition = stats["n"] >= 4
    ref_name = "stratum" if comparable else "provisional acquisition"
    t.update(baseline=center if comparable else None, mad=mad if comparable else None,
             baseline_n=stats["n"], peak_deviation=pk-center if comparable else None,
             modified_z=.67448975*(pk-center)/mad if comparable and mad else None)
    hits = []

    def flag(kind, ref, observed, baseline, rule):
        t["flags"].append(kind)
        hits.append(dict(kind=kind, observed=observed, baseline=baseline, deviation=observed-baseline,
                         threshold=rule, **t["evidence"][ref]))

    if n < 3:
        flag("short_trace", "end", n, stats["count_median"], "Fewer than three finite paired points")
    elif span == 0:
        flag("flatline", "peak", pk, center if comparable else lo, f"max − min = 0 across {n} points")
    if acquisition and n >= 3 and n < .5 * stats["count_median"]:
        flag("short_trace", "end", n, stats["count_median"], f"Point count < 0.5 × {ref_name} median")
    if span > 0 and t["equal_peak_count"] >= max(5, .1*n):
        shape = ("flat-top plateau at peak" if t["peak_run_count"] == 1 else
                 f"separate returns to peak across {t['peak_run_count']} runs")
        flag("upper_plateau", "peak", pk, center if comparable else start,
             f"{shape}, {t['equal_peak_count']}/{n} equal maxima. "
             "Exploratory screen ≥10% and ≥5 points.")
    # A partial recording that begins near the peak has no usable zero anchor.
    if (acquisition and span > 0 and abs(initial) <= .25 * abs(center)
            and abs(start-initial) > max(.2*span, 3.5*zero_mad/.67448975)):
        flag("baseline_offset", "start", start, initial,
             f"|start − {ref_name} median| > max(20% of span, 3.5 × start MAD/0.67448975), MAD {zero_mad:g}. "
             "Requires |median start| ≤25% of |median peak|.")
    if n >= 10 and span > 0 and t["max_abs_step"] > .5*span:
        flag("sharp_spike", "jump", t["max_abs_step"], span*.5,
             "Largest absolute adjacent step > 50% of range, screen for fracture or discontinuity")
    if n >= 10 and .05*(n-1) < t["axis_decreases"] < .95*(n-1):
        flag("axis_reversal", "reversal", t["axis_decreases"], 0, "5–95% negative axis steps, check intended cycling")
    if comparable:
        if mad and abs(t["modified_z"]) >= 3.5:
            flag("peak_outlier", "peak", pk, center,
                 f"|0.67448975 × (peak − stratum median)/MAD| ≥ 3.5, MAD {mad:g} (exploratory)")
        if not mad and abs(pk-center) > max(.05*abs(center), 1e-12):
            flag("peak_outlier", "peak", pk, center, "MAD = 0, absolute deviation > max(5% of |median|, 1e−12), heuristic")
    for source, params in [("case.json", case.get("thresholds", {}))] + [
            (s["source_file"], s["constants"]) for s in scripts]:
        if not isinstance(params, dict):
            continue
        for key, v in params.items():
            if not re.match(r"(?i)^(?:peak_max|max_load|load_cell_max|load_limit|load_capacity|peak_limit|clip_limit)(?:_?(?:kN|N|mN|MPa))?$", key):
                continue
            limit, unit = numeric(v), _unit(key)
            if limit is None:
                continue
            if unit in _FORCE and t["unit"] in _FORCE:
                limit *= _FORCE[unit] / _FORCE[t["unit"]]
            elif unit != t["unit"] and unit != "unknown":
                continue
            if pk > limit:
                flag("load_limit", "peak", pk, limit, f"Peak > {source} {key} = {v}. Confirm applicability to this channel.")
    if t["formula_check"] == "mismatch":
        flag("formula_mismatch", "peak", t["expected_in_report_scale"], t["reported_peak"],
             "Replayed peak vs " + t["reported_at"]["source_file"] + " " + t["reported_at"]["original_coordinate"] +
             " outside max(1e−6 relative, 1e−8 absolute) agreement tolerance")
    return hits


def _attribution(t, hit):
    """Compare physical and recording mechanisms by their testable signatures."""
    sid, pk, n = t["specimen_id"], t["peak"], t["point_count"]
    near = (f"Median peak {t['baseline']:.8g} among {t['baseline_n']} in {t['group']}"
            if t["baseline"] is not None else "No reliable peer distribution")
    starts = f"Start {t['initial']:.8g}, peak {pk:.8g}, final {t['final']:.8g} {t['unit']}"
    travel = f"{t['x_header']} changes from {t['x_start']:.8g} to {t['x_end']:.8g}"
    if t["x_start"] == t["x_end"]:
        travel = f"{t['x_header']} starts and ends at {t['x_start']:.8g}"
    label = hit["kind"]
    if label == "flatline":
        tests = [
            ("Frozen or disabled acquisition channel", f"All {n} readings equal {pk:g} {t['unit']} at export precision.",
             "Small live fluctuations may round away. Varying native ADC codes would rule out a frozen channel."),
            ("Fixture failed to engage the specimen", f"{travel} without a contact transient or load rise.",
             "An unloaded live transducer may still show noise. A synchronized record of sustained contact and bending would contradict non-engagement.")]
        action = "Compare native ADC codes and channel-enable state with the pre-run zero and export for the same interval."
        branches = ("If frozen or disabled, quarantine that interval and request a verified repeat.",
                    "If live, check export resolution and mapping, then verify engagement on synchronized fixture records. Hold if unavailable.")
    elif label == "upper_plateau":
        refs = t["evidence"]
        shape = (f"{t['equal_peak_count']}/{n} readings equal {pk:g} {t['unit']}, first row {t['peak_row']}, "
                 f"last row {t['last_peak_row']}.")
        if "load_cell" in refs:
            shape += " " + refs["load_cell"]["original_coordinate"] + " " + refs["load_cell"]["quote_or_value"] + "."
        shoulders = [f"{refs[k]['original_coordinate']} ({t[k]} {t['unit']})"
                     for k in ("pre_onset", "post_offset") if k in refs]
        motion = f"{t['x_header']} reads {t['peak_x']:.8g} and {t['last_peak_x']:.8g} at first and last tied peaks."
        if shoulders:
            motion += " Lower adjacent response at " + " and ".join(shoulders) + "."
        tests = [
            ("Possible sensor or ADC clipping", shape,
             "A cell rating alone cannot establish an active clamp. Varying subrange counts would argue against ADC saturation."),
            ("Mechanical yielding or fixture slip", motion,
             "Exact repetition to the last reported digit is unusual during deformation. Check independent force and deformation records for yield or slip.")]
        action = "Compare native ADC counts at the tied peaks and shoulders with the controller range, gain and overload flags."
        branches = ("If clipping is verified, mark the peak as censored and request a range-verified repeat before ranking.",
                    "If counts stay in range, check export limiting and synchronized evidence of yield or slip. Hold the mechanism open if logs are missing.")
    elif label == "load_limit":
        tests = [
            ("Acquisition gain or unit mismatch", f"Exported peak {pk:g} {t['unit']} exceeds the stated channel limit {hit['baseline']:g}.",
             "A matching calibration pulse in the stated units would weigh against a scaling error."),
            ("Transient mechanical overload", f"Observed excess {hit['deviation']:.8g} {t['unit']} at row {t['peak_row']}. {near}.",
             "The threshold may refer to a different controller range. Check the time-matched overload status before inferring overload.")]
        action = "Compare the active gain, load-cell calibration and output units with the method limit and controller event log."
        branches = ("If scaling differs, re-extract in the calibrated units and repeat the limit comparison.",
                    "If scaling agrees, hold the peak for overload review and verify the active range before reuse.")
    elif label == "baseline_offset":
        tests = [
            ("Tare or zero shift", f"First point differs from peers by {hit['deviation']:.8g}.",
             f"Starting position {t['x_start']:g} alone cannot exclude preload."),
            ("Intentional preload", starts, "An isolated start displacement from the stratum baseline weighs against a common preload rule.")]
        action = "Compare pre-contact offset, tare time and programmed preload against the nearest same-group run."
        branches = ("If tare drift is logged, reprocess from the recorded zero and recompute peaks.",
                    "If preload is intentional, stratify on preload and compare only matching runs.")
    elif label == "short_trace":
        tests = [
            ("Truncated export", f"Only {n} finite records through row {t['end_row']}.",
             "A matching native point count and final timestamp would rule out export loss."),
            ("Programmed stop condition", f"{travel}. Final response {t['final']:.8g} {t['unit']}.",
             "Without a controller stop code, the last recorded value may be an interrupted ramp.")]
        action = "Compare native point count and end time with the export before checking programmed stop settings."
        branches = ("If truncated, recover the complete trace and re-extract its peak.",
                    "If complete, confirm the stop code and compare only runs with matching termination rules.")
    elif label == "axis_reversal":
        timing = bool(_select([t["x_header"]], _TIME))
        tests = [
            ("Out-of-order export", f"{t['axis_decreases']} negative steps in {n} recorded points.",
             "Increasing source sequence numbers through every reversal would argue against reordered rows."),
            ("Timer reset between segments" if timing else "Commanded unloading cycle", travel + ".",
             "A continuous native clock without segment resets would contradict a timer restart." if timing else
             "A monotone commanded ramp would exclude intentional cycling. Check actual actuator position.")]
        action = "Compare source sequence numbers before and after each reversal with the exported order."
        branches = ("If reordered, restore native order before re-integrating the response.",
                    "If intact, verify segment boundaries in the controller log before pooling the segments.")
    elif label == "sharp_spike":
        tests = [
            ("Acquisition dropout", f"One step spans {t['max_abs_step']:.8g} {t['unit']}, over half the response range.",
             "A sustained change with a synchronized displacement event weighs against an isolated dropout."),
            ("Sudden contact change or fracture", starts,
             "A one-sample excursion with immediate full recovery would weigh against structural failure.")]
        action = "Inspect native timestamps, channel flags and the adjacent axis samples across the jump."
        branches = ("If acquisition failed, recover the source interval or hold its peak for repeat measurement.",
                    "If sampling is intact, align the jump with fixture video or fracture observations.")
    elif label == "formula_mismatch":
        tests = [
            ("Processing revision or unit conversion", f"Raw {pk:.8g} {t['unit']}, replay {hit['observed']:.8g} {t['reported_unit']}.",
             "A matching script hash and calibration scale would weigh against a method change."),
            ("Misassigned register value", f"The linked cell reports {t['reported_peak']:.8g} {t['reported_unit']}.",
             "The ID join is unique. Check whether the run timestamp on the original export belongs to this specimen.")]
        action = "Check the recorded workbook cell against script revision, unit scale and the export identifier."
        branches = ("If processing differs, regenerate using the authorized formula and preserve both versions.",
                    "If processing matches, quarantine the link and verify the barcode and original acquisition time.")
    else:
        tests = [
            ("Measurement gain or transducer drift", starts,
             "Stable reference loads bracketing this run would weaken a gain-drift explanation."),
            ("Specimen geometry or strength variation", f"{near}. Peak difference {hit['deviation']:.8g}.",
             "A concurrent shift on a reference coupon would instead implicate the test setup.")]
        action = "Compare gain, zero and fixture records with the closest matched run, then re-extract the peak at the cited row."
        branches = ("If a gain or zero change is documented, apply the approved calibration and rerun the comparison.",
                    "If calibration is stable, check dimensions and request a blinded matched replicate before claiming a material effect.")
    unit = {"short_trace":"points", "axis_reversal":"steps", "formula_mismatch":t.get("reported_unit")}.get(label, t["unit"])
    return dict(specimen_id=sid, group=t["group"], unit=unit, peak=t["peak"], peak_row=t["peak_row"],
                flags=t["flags"], peer_baseline=t["baseline"], peer_n=t["baseline_n"],
                causes=[dict(hypothesis=a, support=b, counter=c) for a, b, c in tests],
                check=f"{sid} · {action}", if_confirmed=branches[0], if_rejected=branches[1])


def _summary(group, rows):
    good = [t for t in rows if not t["flags"]]
    item = dict(group=group, unit=rows[0]["unit"],
                excluded=[t["specimen_id"] for t in rows if t["flags"]],
                measure="first recorded maximum response, raw scale")
    for p, rs in (("with", rows), ("without", good)):
        ys = [t["peak"] for t in rs]
        item[p+"_n"] = len(ys)
        item[p+"_mean"] = math.fsum(ys)/len(ys) if ys else None
        item[p+"_median"] = median(ys) if ys else None
    item["trajectory"] = {k: median(t[k] for t in rows) for k in ("initial","peak","final","post_peak_drop")}
    if len({t["x_header"] for t in rows}) == 1:
        item["trajectory"].update(axis=rows[0]["x_header"], peak_x=median(t["peak_x"] for t in rows))
    return item


def _ordering(before, after):
    if after is None:
        return "unavailable"
    if before < 0 < after or before > 0 > after:
        return "flips"
    return "tie changes" if (before == 0) != (after == 0) else "preserved"


def _individual_exclusions(rows, group, ref=None):
    """Remove one trace at a time, retaining every other flag and the original reference."""
    out = []
    for suspect in rows:
        if not suspect["flags"]:
            continue
        remaining = [t["peak"] for t in rows if t is not suspect and
                     (ref is None or t["group"] == suspect["group"])]
        mean = math.fsum(remaining)/len(remaining) if remaining else None
        a, b, diff, order = mean, None, None, "unavailable"
        if ref is not None:
            if suspect["group"] == ref["group"]:
                a, b = group["with_mean"], mean
            else:
                b = ref["with_mean"]
            if remaining:
                diff = a-b
                order = _ordering(group["with_mean"]-ref["with_mean"], diff)
        out.append(dict(specimen_id=suspect["specimen_id"], source_file=suspect["source_file"],
                        excluded_group=suspect["group"], remaining_n=len(remaining),
                        group_mean=a, reference_mean=b, difference=diff, ordering=order))
    return out


def _sensitivity(groups, all_rows, case, result):
    by_channel = defaultdict(list)
    for (channel, group), rows in sorted(groups.items()):
        by_channel[channel].append(_summary(group, rows))
    for channel, items in by_channel.items():
        named = [r for r in items if r["group"] not in ("unresolved", "unstratified")]
        ref = next((r for r in named if r["group"] == case.get("control_group")), None)
        ref = ref or next((r for r in named if r["group"].casefold() in ("control","baseline","对照")), None)
        ref = ref or (named[0] if named else None)
        effects = []
        for other in named:
            if other == ref:
                continue
            before = other["with_mean"]-ref["with_mean"]
            after = (other["without_mean"]-ref["without_mean"]
                     if None not in (other["without_mean"], ref["without_mean"]) else None)
            verdict = _ordering(before, after)
            rows = groups[channel, other["group"]] + groups[channel, ref["group"]]
            other.update(reference_group=ref["group"], with_difference=before, without_difference=after,
                         ordering=verdict, individual_exclusions=_individual_exclusions(rows, other, ref))
            if after is None:
                effects.append("No clean comparison with "+other["group"])
                continue
            effects.append(f"{other['group']} − {ref['group']} mean {before:.8g} → {after:.8g} ({verdict})")
        pooled = _summary("ALL", all_rows[channel])
        if len(named) < 2:
            pooled["individual_exclusions"] = _individual_exclusions(all_rows[channel], pooled)
        items.append(pooled)
        for item in items:
            item["channel"] = channel
            if effects:
                item["conclusion"] = ". ".join(effects)
            elif item["without_mean"] is None:
                item["conclusion"] = "No unflagged trace remains."
            else:
                delta = item["without_mean"]-item["with_mean"]
                item["conclusion"] = f"Mean shift {delta:.8g}. No second identified comparison group."
            result["sensitivity"].append(item)
            trajectory = item["trajectory"]
            turning = (f" Median peak location {trajectory['peak_x']:.8g} on {trajectory['axis']}."
                       if "peak_x" in trajectory else "")
            result["trends"].append(dict(group=item["group"], summary=(
                f"{item['group']} · {channel} · n={item['with_n']}, mean of peaks {item['with_mean']:.8g}, "
                f"median start → maximum → end {trajectory['initial']:.8g} → {trajectory['peak']:.8g} → "
                f"{trajectory['final']:.8g}.{turning} " + item["conclusion"])))


def analyze(root, files, tables, case):
    result = {k: [] for k in ("traces", "joins", "matlab", "sensitivity", "anomalies", "trends", "limits",
                               "blockers", "evidence", "strata")}
    scripts, evidence, limits = result["matlab"], result["evidence"], result["limits"]
    paths = []
    identifiers = set()
    for name in sorted(files):
        path = root/name
        try:
            if path.suffix.lower() == ".m":
                scripts.append(_script(path, name, evidence))
            elif is_trace(path):
                with path.open(encoding="utf-8-sig") as src:
                    sid = _header(src)[6]
                identifiers.update(s.casefold() for s in (name, path.name, path.stem, sid or ""))
                paths.append((name, path, sid))
        except (ValueError, OSError, csv.Error) as exc:
            result["blockers"].append(f"{name} · {exc}")
    if not paths:
        result["blockers"].append("No readable trace for processing audit.")
        return result
    if scripts:
        limits.append("Static MATLAB audit only. Confirm the script revision, channel mapping, units and threshold scope. Unresolved lines were not executed.")
    index = _metadata(tables, case, evidence, identifiers - {""})
    if not index:
        limits.append("No specimen register with recognizable identifiers. Unstratified screens require comparable conditions.")
    used, groups, all_rows = set(), defaultdict(list), defaultdict(list)
    ids = {}
    for name, path, sid in paths:
        if not sid:
            explicit = {m["specimen_id"] for k in (name, path.name, path.stem)
                        for m in index.get(k.casefold(), []) if m["specimen_id"] and m["trace_file"]}
            if len(explicit) == 1:
                sid = next(iter(explicit))
        ids[name] = sid or path.stem
    counts = Counter(s.casefold() for s in ids.values())
    for name, path, _ in paths:
        try:
            tr, values = _read(path, name, limits)
        except (ValueError, OSError, csv.Error, ArithmeticError) as exc:
            result["blockers"].append(f"{name} · {exc}")
            continue
        if tr["invalid_rows"]:
            result["blockers"].append(f"{name} · {len(tr['invalid_rows'])} malformed rows. See invalid_rows before interpretation.")
        if tr["specimen_id"] != ids[name]:
            tr.update(specimen_id=ids[name], id_source="workbook filename")
        evidence.extend(tr["evidence"].values())
        join = _join(tr, path, index, counts, used, limits)
        _audit(tr, values, scripts, join, limits)
        result["traces"].append(tr)
        result["joins"].append(join)
        channel = ("stress" if re.search(r"(?i)stress|应力", tr["response_header"]) else "load") + " " + tr["unit"]
        groups[channel, tr["group"]].append(tr)
        all_rows[channel].append(tr)
    for entries in index.values():
        for entry in entries:
            if id(entry) not in used:
                used.add(id(entry))
                result["joins"].append(dict(specimen_id=entry["specimen_id"], status="missing_trace", matches=[entry]))
                limits.append(f"{entry['source_file']} {entry['sheet']} row {entry['row']} has no linked trace.")
    for (channel, group), traces in sorted(groups.items()):
        stats = _cohort(traces)
        result["strata"].append(dict(channel=channel, group=group, **stats))
        if stats["n"] < 4 or group == "unresolved":
            limits.append(f"{group} {channel} lacks four confirmed comparable records. "
                          "No peak distribution test. Timing and zero screens are provisional.")
        for tr in traces:
            hits = _detect(tr, stats, case, scripts)
            if hits:
                result["anomalies"].append(dict(**hits[0], **_attribution(tr, hits[0]), screens=hits))
    _sensitivity(groups, all_rows, case, result)
    if scripts and any(t["processed_peak"] is None for t in result["traces"]):
        limits.append("At least one processing chain unresolved. Verify data(:,column), filtering and script selection before comparing processed peaks.")
    limits.append("Raw peak sensitivity excludes flagged traces as a scenario only. The first ordered group is a descriptive reference if no control is designated.")
    return result
