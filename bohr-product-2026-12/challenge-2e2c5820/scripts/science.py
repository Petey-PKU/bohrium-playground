"""Single constraint evaluator shared by original plans, batch tools and counterfactuals."""
import re
import math
from statistics import NormalDist
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D, InvalidOperation, ROUND_CEILING
from collections import defaultdict
from itertools import product, islice
from copy import deepcopy
from graphlib import TopologicalSorter, CycleError
from inputs import many, first, name, dump, loads

DOMAINS = ("hypotheses_and_variables", "controls", "equipment_and_materials",
           "time_cost_and_samples", "parameter_ranges", "risks_and_contingencies", "ethics_and_safety")
UNITS = {}
for family, groups in {
    "volume": "L:1 mL:.001 uL:.000001 nL:.000000001",
    "mass": "kg:1000 g:1 mg:.001 ug:.000001 ng:.000000001",
    "time": "d:86400 day:86400 days:86400 h:3600 hr:3600 hour:3600 hours:3600 min:60 s:1 ms:.001",
    "length": "m:1 cm:.01 mm:.001 um:.000001 nm:.000000001",
    "concentration": "M:1 mM:.001 uM:.000001 nM:.000000001 mol/L:1 mmol/L:.001",
    "pressure": "Pa:1 kPa:1000 MPa:1000000 bar:100000",
    "temperature": "K:1 C:1 °C:1",
    "count": "sample:1 samples:1 count:1 subjects:1 participants:1",
    "power": "W:1 mW:.001 kW:1000",
    "frequency": "Hz:1 kHz:1000 MHz:1000000",
}.items():
    for pair in groups.split():
        u, factor = pair.split(":")
        UNITS[u] = (family, D(factor))


def num(x, default=None):
    try:
        v = D(str(x).strip())
        if v.is_finite() and abs(v.adjusted()) <= 500:
            return v
    except (ValueError, InvalidOperation):
        pass
    return default


def unit(u):
    return str(u or "").strip().replace("μ", "u").replace("µ", "u")


def convert(v, a, b):
    a, b, v = unit(a), unit(b), num(v)
    if v is None:
        return None
    if a == b:
        return v
    if a not in UNITS or b not in UNITS or UNITS[a][0] != UNITS[b][0]:
        return None
    if UNITS[a][0] == "temperature":
        return v + (D("273.15") if b == "K" else -D("273.15") if a == "K" else 0)
    return v * UNITS[a][1] / UNITS[b][1]


def values(spec):
    x = first(spec, "allowed_values values allowed options", [])
    if isinstance(x, str):
        try:
            return many(loads(x))
        except ValueError:
            return [y.strip() for y in re.split(r"[,;|]", x) if y.strip()]
    return many(x)


def domain(x, spec):
    d = x if isinstance(x, dict) else {"value": x}
    v, a, b = d.get("value"), d.get("unit"), spec.get("unit")
    if isinstance(v, str) and not a:
        m = re.fullmatch(r"([+-]?[\d.]+)\s*([a-zA-Z°μµ%/]+)", v)
        if m:
            v, a = m.groups()
    allowed = values(spec)
    lo, hi = (num(first(spec, k)) for k in ("min min_value", "max max_value"))
    if b and not a:
        return None, "MISSING_PARAMETER_UNIT"
    if a and not b:
        return None, "UNVERIFIED_DOMAIN_UNIT"
    value = convert(v, a, b)
    if value is None:
        if not a and not b and allowed and isinstance(v, str) and num(v) is None:
            return v, None if v in allowed else "PARAMETER_OUT_OF_DOMAIN"
        return None, "PARAMETER_UNIT_MISMATCH" if num(v) is not None else "INVALID_PARAMETER"
    if allowed and value not in [num(t) for t in allowed] or lo is not None and value < lo or hi is not None and value > hi:
        return value, "PARAMETER_OUT_OF_DOMAIN"
    if not allowed and lo is None and hi is None:
        return value, "UNVERIFIED_DOMAIN"
    return value, None


def instant(x):
    try:
        dt = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt
    except (ValueError, OverflowError):
        return None


def parameter_text(key, proposed, normalized, spec):
    pair = proposed if isinstance(proposed, dict) else {"value": proposed}
    u = spec.get("unit", "")
    text = f'{key} {pair.get("value")} {pair.get("unit","")}'.strip()
    if normalized is not None and pair.get("unit") != u and u:
        text += f" = {normalized} {u}"
    choices = values(spec)
    if choices:
        return text + " · permitted " + ", ".join(map(str, choices)) + (" " + u if u else "")
    bounds = [sign + " " + str(first(spec, k)) for sign, k in [("≥", "min min_value"), ("≤", "max max_value")]
              if first(spec, k) is not None]
    return text + (" · " + " and ".join(bounds) + " " + u if bounds else " · verify domain")


def hours(delta):
    return D(delta.days * 86400 + delta.seconds) / 3600 + D(delta.microseconds) / 3600000000


def stamp(dt):
    return dt.isoformat().replace("+00:00", "Z")


def offset(h):
    return timedelta(microseconds=round(h * 3600000000))


def calendar_bounds(schedule, slots, occupied, order):
    """Anchor the dependency path at each unambiguous fixed slot independently."""
    rows = schedule["tasks"]
    calendar, limits = [], []
    for resource, windows in slots.items():
        if not windows:
            continue
        if len(windows) != 1 or len(occupied[resource]) != 1 or schedule["elapsed_hours"] is None:
            limits.append(f"{resource} requires a verified step-to-slot assignment and complete dependencies.")
            continue
        a, z, _ = windows[0]
        sid, runtime = occupied[resource][0]
        row = rows[sid]
        parts = row["parts_hours"]
        # Active setup/cooldown consume the slot unless runtime isolates the read itself.
        before = parts.get("setup", 0) if runtime == parts.get("duration") else 0
        if runtime <= 0 or runtime + before > row["duration"] - parts.get("wait", 0):
            limits.append(f"{resource} requires a breakdown of elapsed and occupied hours.")
            continue
        prep = row["start"] + before
        span = hours(z-a)
        overrun = max(D(0), runtime - span)
        equipment_end = prep + span + overrun
        # Propagate through descendants only. At joins, retain other prerequisites
        # and release constraints from the original forward pass.
        finish = {sid: equipment_end + (row["duration"] - before - runtime)}
        for key in order:
            prior = [finish[k] for k in rows[key]["depends_on"] if k in finish]
            if prior:
                finish[key] = max(rows[key]["start"], max(prior)) + rows[key]["duration"]
        post = max(finish.values()) - equipment_end
        try:
            latest = a - offset(prep)
            earliest = z + offset(overrun + post)
        except OverflowError:
            limits.append(f"{resource} dates fall outside the supported calendar.")
            continue
        calendar.append(dict(resource=resource, step_id=sid, booking_start=stamp(a), booking_end=stamp(z),
                             prep_hours=prep, latest_prep_start=stamp(latest), ready_at_booking=stamp(latest + offset(prep)),
                             post_hours=post, overrun_hours=overrun, earliest_post_booking_finish=stamp(earliest)))
    schedule.update(calendar=calendar, calendar_limits=limits)


def power_size(d):
    # Two independent, equal-sized arms, normal approximation, two-sided alpha.
    alpha, target, effect = (num(d.get(k)) for k in ("alpha", "power", "effect_size"))
    if None in (alpha, target, effect) or not (0 < alpha < 1 and D(".5") < target < 1 and effect > 0):
        raise ValueError("Require 0<alpha<1, .5<power<1 and positive standardized effect")
    z = NormalDist().inv_cdf
    return math.ceil(2 * ((z(1 - float(alpha) / 2) + z(float(target))) / float(effect)) ** 2)


def resource_names(d):
    for k in "equipment equipment_required required_equipment instruments materials materials_required required_materials reagents reagents_required resources_required required_resources resources".split():
        section = "equipment" if "equipment" in k or k == "instruments" else "materials" if "material" in k or "reagent" in k else "resources"
        for x in many(d.get(k)):
            if isinstance(x, dict) and not name(x):
                for n in x:
                    yield section, n, k
            else:
                yield section, name(x) if isinstance(x, dict) else str(x), k


def pathget(obj, path):
    for k in path:
        obj = obj[int(k)] if isinstance(obj, list) else obj[k]
    return obj


def setpath(obj, path, value):
    keys = path.split(".")
    parent = pathget(obj, keys[:-1])
    parent[int(keys[-1]) if isinstance(parent, list) else keys[-1]] = deepcopy(value)


def refs(mapping, path):
    while path:
        if path in mapping:
            return mapping[path]
        path = path[:-1]
    return []


def approval(x):
    text = dump(x).lower()
    if re.search(r"\b(false|pending|unapproved|denied|rejected|expired|awaiting|no approval|not(?: yet)? (?:approved|granted)|not received)\b|未批|待批|未获|待审|未通过|拒绝", text):
        return False
    return bool(re.search(r'\b(approved|granted|cleared)\b(?!":)|"approved":true|已获批|审批通过', text))


class Review:
    def __init__(self, plan, contracts, contract_refs=None, update=None, extra=()):
        self.p, self.c = plan["data"], contracts
        self.meta = {k: v for k, v in plan.items() if k not in ("data", "refs", "order")}
        self.pr, self.cr = plan["refs"].copy(), contract_refs or {}
        for key, aliases in (("steps", "tasks schedule timeline duration_hours duration_days wait_hours"),
                             ("bookings", "requested_bookings booking_windows reservations"),
                             ("cost_items", "budget_items costs line_items")):
            if (key,) not in self.pr:
                self.pr[key,] = [v for alt in aliases.split() for v in self.pr.get((alt,), [])]
        self.up = update or {}
        self.issues, self.math, self.extra = [], {}, extra
        self.links = defaultdict(list)
        self.resources, self.leads = {}, {}
        self.use = defaultdict(lambda: D(0))
        self.bookings = many(first(self.p, "bookings requested_bookings booking_windows reservations"))
        self.steps = many(first(self.p, "steps tasks schedule timeline"))
        self.items = many(first(self.p, "cost_items budget_items costs line_items"))
        self.required = list(resource_names(self.p))

    def link(self, i, *paths):
        ids = []
        for path in paths:
            if isinstance(path, str):
                path = (path,)
            ids.extend(refs(self.cr if path[0] == "$" else self.pr, path[1:] if path[0] == "$" else path))
        self.links[i].extend(ids)
        return list(dict.fromkeys(ids))

    def issue(self, i, code, detail, *paths, hard=True, gap=None):
        ids = self.link(i, *paths)
        if not ids:
            ids = self.links[i][:1] or self.link(i, "plan_id", "version", "prose")[:1]
        self.issues.append(dict(domain=DOMAINS[i], code=code, detail=str(detail), gap=gap,
                                severity="blocker" if hard else "unverified", evidence_ids=ids))

    def budget(self):
        cap = num(self.c.get("budget_cap"))
        lines, subtotal, known = [], D(0), bool(self.items)
        self.link(3, "cost_items", "budget_items", "costs", "line_items", ("$", "budget_cap"))
        if not known:
            self.issue(3, "MISSING_COSTS", "Obtain itemized estimate", hard=False)
        for j, item in enumerate(self.items):
            d = item if isinstance(item, dict) else {}
            n, qty = name(d), num(first(d, "qty quantity hours count"))
            rate = num(self.c.get("pricing", {}).get(n))
            loc = (("cost_items", j), ("$", "pricing", n))
            ids = self.link(3, *loc)
            claimed = num(first(d, "unit_price price rate"))
            if rate is None or rate < 0:
                self.issue(3, "MISSING_UNIT_PRICE", n + " request signed rate", *loc, hard=False)
                rate = None
            elif claimed is not None and rate != claimed:
                self.issue(3, "PLAN_PRICE_CONFLICT", f"{n} self-report {claimed}, contract {rate}", *loc, hard=False)
            if qty is None or qty < 0:
                self.issue(3, "MISSING_QUANTITY", n + " verify quantity", *loc, hard=False)
                qty = None
            cost = qty * rate if None not in (qty, rate) else None
            if cost is None:
                known = False
            else:
                subtotal += cost
            spec = self.resources.get(n, {})
            if qty is not None and (num(spec.get("hourly_rate")) is not None or unit(d.get("unit")) in ("h", "hour", "hours", "hr") or "hours" in d):
                self.use[n] += qty
            lines.append(dict(item=n, quantity=qty, unit_price=rate, self_reported=claimed, subtotal=cost, evidence_ids=ids))
        declared = num(first(self.p, "declared_total_cost total_cost declared_cost"))
        if known and declared is not None and subtotal != declared:
            self.issue(3, "PLAN_TOTAL_ARITHMETIC_MISMATCH", f"declared {declared} vs {subtotal}", "declared_total_cost", "cost_items", gap=subtotal-declared)
        if cap is not None and subtotal > cap:
            self.issue(3, "BUDGET_EXCEEDED", f"known cost {subtotal} > {cap}", "cost_items", ("$", "budget_cap"),
                       *(("$", "pricing", l["item"]) for l in lines), gap=subtotal-cap)
        elif cap is None:
            self.issue(3, "MISSING_BUDGET_CAP", "Confirm funding ceiling", hard=False)
        self.math["budget"] = dict(lines=lines, recomputed_total=subtotal if known else None,
                                   known_subtotal=subtotal, cap=cap, currency=self.c.get("currency"))

    def inventory(self):
        used = set()
        for d in self.steps + self.bookings + self.items:
            if isinstance(d, dict) and name(d) and ("resource" in d or "equipment" in d or any(
                    name(d) in self.c.get(k, {}) for k in ("equipment", "materials", "resources"))):
                if not any(n == name(d) for _, n, _ in self.required):
                    self.required.append(("resources", name(d), "steps" if d in self.steps else "bookings" if d in self.bookings else "cost_items"))
        result = []
        if not self.required:
            self.issue(2, "MISSING_INVENTORY", "List required resources and specifications", hard=False)
        for section, n, k in self.required:
            if (section, n) in used:
                continue
            used.add((section, n))
            keys = [section, "resources"] if section != "resources" else ["resources", "equipment", "materials"]
            found = next((key for key in keys if n in self.c.get(key, {})), section)
            spec = self.c.get(found, {}).get(n, {})
            self.resources[n] = spec
            paths = (k, ("$", found, n))
            self.link(2, *paths)
            raw = str(first(spec, "status availability available state", "")).lower()
            state = "unverified"
            for dest, opts in [
                ("unavailable", ("unavailable", "false", "no", "not available", "out_of_stock", "不可用", "缺货")),
                ("available", ("available", "true", "yes", "in_stock", "ready", "已具备", "可用")),
                ("procurement_needed", ("procurement_needed", "purchase", "需采购")),
                ("outsourceable", ("outsourceable", "external", "可外协"))]:
                if raw in opts:
                    state = dest
            lead = num(spec.get("lead_time_hours"))
            if lead is None and num(spec.get("lead_time_days")) is not None:
                lead = num(spec["lead_time_days"]) * 24
            if state != "available":
                self.issue(2, "RESOURCE_" + state.upper(), f"{found}/{n} {state}, confirm supply or substitute", *paths, hard=state == "unavailable")
            if lead is not None:
                self.leads[n] = lead
            elif state in ("procurement_needed", "outsourceable"):
                self.issue(3, "MISSING_LEAD_TIME", n + " confirm delivery", *paths, hard=False)
            result.append(dict(category=found, name=n, status=state, lead_hours=lead))
        self.math["resources"] = result

    def schedule(self):
        cap = num(self.c.get("deadline_hours"))
        if cap is None and num(self.c.get("deadline_days")) is not None:
            cap = num(self.c["deadline_days"]) * 24
        start, end = [instant(self.c.get(k)) for k in ("start_date", "deadline_date")]
        if start and end and start.tzinfo == end.tzinfo:
            cap = min(cap, hours(end-start)) if cap is not None else hours(end-start)
        paths = ("steps", "tasks", "schedule", "timeline", ("$", "deadline_hours"), ("$", "deadline_days"),
                 ("$", "start_date"), ("$", "deadline_date"))
        self.link(3, *paths)
        tasks = [s if isinstance(s, dict) else {} for s in self.steps]
        if not tasks and any(k in self.p for k in ("duration_hours", "duration_days", "wait_hours")):
            tasks = [self.p]
            self.link(3, "duration_hours", "duration_days", "wait_hours")
        dag = any(any(k in t for k in ("depends_on", "after", "dependencies")) for t in tasks)
        deps, rows, used = {}, {}, defaultdict(lambda: D(0))
        occupied, order = defaultdict(list), []
        prev, unknown = None, False
        if cap is None:
            self.issue(3, "MISSING_DEADLINE", "Verify deadline", hard=False)
        if not tasks:
            self.issue(3, "MISSING_SCHEDULE", "Request task sequence and elapsed times", hard=False)
        for j, t in enumerate(tasks):
            sid = str(first(t, "step_id task_id id name", j+1))
            if sid in deps:
                self.issue(3, "DUPLICATE_STEP", sid, *paths)
                unknown = True
            deps[sid] = list(map(str, many(first(t, "depends_on after dependencies")))) if dag else ([prev] if prev else [])
            prev = sid
            res = str(first(t, "equipment resource instrument reagent", ""))
            lead = self.leads.get(res, D(0))
            begin, finish = [num(t.get(k)) for k in ("start_day", "end_day")]
            release = begin * 24 if begin is not None else num(t.get("start_hour"))
            if release is not None and release < lead:
                self.issue(3, "LEAD_TIME_GATING_VIOLATION", sid + " begins before delivery", *paths, gap=lead-release)
            parts = {}
            for kind in ("duration", "wait", "setup", "cooldown"):
                for suffix, scale in [("_hours", 1), ("_days", 24), ("_minutes", D(1)/60)]:
                    if kind + suffix in t:
                        v = num(t[kind + suffix])
                        if v is None or v < 0:
                            unknown = True
                            self.issue(3, "UNKNOWN_DURATION", sid + " " + kind, ("steps", j), hard=False)
                        else:
                            parts[kind] = v * scale
                        break
            if None not in (begin, finish) and finish < begin:
                self.issue(3, "INVALID_TIME_RANGE", sid + " ends before its start", ("steps", j))
            if "duration" not in parts and None not in (begin, finish) and finish >= begin:
                parts["duration"] = (finish - begin) * 24
            eq = num(first(t, "equipment_hours runtime_hours"))
            if "duration" not in parts and eq is not None and eq >= 0:
                self.issue(3, "UNKNOWN_DURATION", sid + " confirm elapsed time beyond occupancy", ("steps", j), hard=False)
                parts["duration"] = eq
                unknown = True
            if not parts or ("duration" not in parts and "wait" not in parts):
                unknown = True
                self.issue(3, "UNKNOWN_DURATION", sid + " verify task duration", ("steps", j), hard=False)
            if res and (t.get("equipment") or num(self.resources.get(res, {}).get("hourly_rate")) is not None or any(isinstance(b, dict) and name(b) == res for b in self.bookings)):
                runtime = eq if eq is not None else sum(v for k, v in parts.items() if k != "wait")
                used[res] += runtime
                occupied[res].append((sid, runtime))
            elif eq is not None and len(self.bookings) == 1 and isinstance(self.bookings[0], dict):
                res = name(self.bookings[0])
                used[res] += eq
                occupied[res].append((sid, eq))
            rows[sid] = dict(parts_hours=parts, duration=sum(parts.values(), D(0)), depends_on=deps[sid],
                             release=max(lead, release or D(0)))
        for n, h in used.items():
            self.use[n] = max(h, self.use[n])
        for n, h in (self.p.get("equipment_hours") or {}).items() if isinstance(self.p.get("equipment_hours"), dict) else []:
            if num(h) is not None:
                self.use[n] = max(num(h), self.use[n])
        try:
            for sid in TopologicalSorter(deps).static_order():
                if sid not in rows:
                    self.issue(3, "UNKNOWN_DEPENDENCY", sid, *paths)
                    unknown = True
                    continue
                row = rows[sid]
                row["start"] = max([row["release"]] + [rows[k]["finish"] for k in deps[sid] if k in rows])
                row["finish"] = row["start"] + row["duration"]
                order.append(sid)
        except CycleError:
            unknown = True
            self.issue(3, "SCHEDULE_DEPENDENCY_CYCLE", "Correct cyclic dependencies", *paths)
        elapsed = max((s.get("finish", 0) for s in rows.values()), default=None)
        for resource, lead in self.leads.items():
            if not any(resource in (t.get("resource"), t.get("equipment"), t.get("reagent")) for t in tasks):
                if elapsed is not None:
                    elapsed = max(elapsed, lead)
                if lead:
                    self.issue(3, "UNPLACED_LEAD_TIME", resource + " assign delivery to consuming step", *paths, hard=False)
        if elapsed is not None and cap is not None and elapsed > cap:
            self.issue(3, "DEADLINE_EXCEEDED", f"{elapsed} h > {cap} h", *paths, gap=elapsed-cap)
        self.math["schedule"] = dict(mode="CPM" if dag else "serial", tasks=rows, deadline_hours=cap,
                                     elapsed_hours=None if unknown else elapsed,
                                     effective_critical_path_days=elapsed / D(24) if not unknown and elapsed is not None else None)
        slots = self.capacity(start, end)
        calendar_bounds(self.math["schedule"], slots, occupied, order)

    def capacity(self, start, end):
        slots, busy, windows = defaultdict(list), defaultdict(list), defaultdict(list)
        for group, seq, target in [("bookings", self.bookings, slots), ("existing_bookings", self.c.get("existing_bookings", []), busy),
                                   ("booking_windows", self.c.get("booking_windows", []), windows)]:
            for j, b in enumerate(seq):
                b = b if isinstance(b, dict) else {}
                n = name(b)
                loc = (group, j) if target is slots else ("$", group, j)
                a, z = [instant(first(b, k)) for k in ("start start_time", "end end_time")]
                if not a or not z or a.tzinfo != z.tzinfo or z <= a:
                    self.issue(3, "INVALID_BOOKING", n + " confirm start/end and timezone", loc, hard=False)
                    continue
                target[n].append((a, z, loc))
                self.link(3, loc)
        for n, spec in self.resources.items():
            if (num(spec.get("hourly_rate")) is not None or spec.get("booking_required") or n in windows or n in busy
                    or any(k == "equipment" and eq == n for k, eq, _ in self.required)):
                self.use.setdefault(n, None)
        ledger = {}
        for n in sorted(set(slots) | set(self.use)):
            need = self.use.get(n)
            locs = ("steps", "cost_items", "bookings", "equipment_hours", ("$", "resources", n))
            if need is None or need <= 0:
                self.issue(3, "UNVERIFIED_RUNTIME", n + " verify runtime", *locs, hard=False)
            available = num(first(self.resources.get(n, {}), "capacity_hours available_hours"))
            if slots[n]:
                if len({a.tzinfo for a, _, _ in slots[n]+busy[n]+windows[n]}) > 1:
                    self.issue(3, "UNVERIFIED_TIMEZONE", n, *locs, hard=False)
                    available = None
                else:
                    total, last = D(0), None
                    for a, z, loc in sorted(slots[n]):
                        if any(dt and dt.tzinfo != a.tzinfo for dt in (start, end)):
                            self.issue(3, "UNVERIFIED_TIMEZONE", n, loc, hard=False)
                        elif (start and a < start) or (end and z > end):
                            self.issue(3, "BOOKING_OUTSIDE_PROJECT", n, loc)
                        if windows[n] and not any(l <= a and z <= r for l, r, _ in windows[n]):
                            self.issue(3, "OUTSIDE_BOOKING_WINDOW", n, loc, *(w[2] for w in windows[n]))
                        for l, r, other in busy[n]:
                            if a < r and z > l:
                                left, right = max(a, l), min(z, r)
                                gap = hours(right - left)
                                owner = first(self.c["existing_bookings"][other[-1]], "owner purpose", "existing booking")
                                detail = (f"{n} overlap {stamp(left)} to {stamp(right)} ({gap:.6g} h) "
                                          f"against {owner} {stamp(l)} to {stamp(r)}")
                                self.issue(3, "BOOKING_CONFLICT_OVERLAP", detail, loc, other, gap=gap)
                                self.issues[-1].update(overlap_start=stamp(left), overlap_end=stamp(right), duration_hours=gap)
                        if last and a < last:
                            self.issue(3, "BOOKING_SELF_OVERLAP", n, "bookings")
                        total += max(D(0), hours(z-max(a, last or a)))
                        last = max(z, last or z)
                    available = min(available, total) if available is not None else total
            if available is None:
                self.issue(3, "UNVERIFIED_CAPACITY", n + " obtain confirmed windows", *locs, hard=False)
            elif need is not None and need > available:
                self.issue(3, "BOOKING_CAPACITY_DEFICIT", f"{n} {need} h > {available} h", *locs, gap=need-available)
            ledger[n] = dict(required_hours=need, capacity_hours=available)
        self.math["schedule"]["capacity"] = ledger
        return slots


    def samples(self):
        s = self.p.get("samples")
        stock = self.c.get("sample_supply", {})
        if not isinstance(stock, dict):
            stock = {"available": stock}
        locs = ("samples", ("$", "sample_supply"), ("$", "attrition_method"))
        self.link(3, *locs)
        result = self.math["samples"] = dict(required_with_attrition=None)
        if not isinstance(s, dict) or first(s, "groups arms replicates n_per_group count n") is None:
            self.issue(3, "MISSING_SAMPLE_PLAN", "Confirm group sizes, losses, origin and storage", *locs, hard=False)
            return
        groups = num(first(s, "groups arms", 1))
        reps = num(first(s, "replicates n_per_group count n", 1))
        cond, time = num(s.get("conditions", 1)), num(s.get("timepoints", 1))
        amount = num(first(s, "per_sample_amount aliquot", 1))
        loss = num(first(s, "attrition_rate loss_margin", 0))
        u = s.get("unit", "samples")
        method = self.c.get("attrition_method", s.get("attrition_method", "retention" if "n_per_group" in s else "margin"))
        if any(x is None or x <= 0 or x != int(x) for x in (groups, reps, cond, time)) or amount is None or amount <= 0 or loss is None or not 0 <= loss < 1:
            self.issue(3, "INVALID_SAMPLE_INPUT", "Verify positive counts and 0 ≤ loss fraction < 1", *locs)
            return
        if "power" in s or "effect_size" in s:
            try:
                needed = power_size(s)
                result["approx_min_per_group"] = needed
                if reps < needed:
                    self.issue(3, "POWER_SHORTFALL", f"{reps} < {needed} per group", *locs, gap=needed-reps)
            except (ValueError, OverflowError, ZeroDivisionError):
                self.issue(3, "UNVERIFIED_POWER", "Check effect size, power and alpha", *locs, hard=False)
        base = groups * cond * reps * time * amount
        if "attrition_rate" not in s and "loss_margin" not in s:
            self.issue(3, "UNVERIFIED_ATTRITION", "Loss not specified. Demand is a lower bound", *locs, hard=False)
        if method == "retention":
            result["required_per_arm"] = (reps / (1-loss)).to_integral_value(rounding=ROUND_CEILING)
            required = groups * cond * result["required_per_arm"] * time * amount
            formula = "groups × conditions × ceil(n/(1-loss)) × timepoints × amount"
        else:
            required = base * (1 + loss)
            if unit(u) in ("samples", "count", "participants", "subjects"):
                required = required.to_integral_value(rounding=ROUND_CEILING)
            formula = "initial demand × (1+loss allowance), round counts up"
            if method != "margin":
                self.issue(3, "UNVERIFIED_ATTRITION", str(method), *locs, hard=False)
        supply = num(first(stock, "available total_available available_supply count quantity"))
        au = stock.get("unit", "samples" if u == "samples" else None)
        avail = convert(supply, au, u)
        if supply is None or not au:
            self.issue(3, "MISSING_SAMPLE_SUPPLY", "Confirm stock and units with custodian", *locs, hard=False)
        elif avail is None:
            self.issue(3, "SAMPLE_UNIT_MISMATCH", f"{au} vs {u}", *locs)
        elif required > avail:
            self.issue(3, "SAMPLE_SHORTFALL", f"{required} {u} > {avail} {u}", *locs, gap=required-avail)
        if num(s.get("declared_total_required")) not in (None, required):
            self.issue(3, "SAMPLE_ARITHMETIC_MISMATCH", f"reconcile against {required}", *locs)
        result.update(required_base=base, required_with_attrition=required, unit=u, formula=formula,
                      available_in_req_unit=avail, method=method, factors=[groups, cond, reps, time, amount, loss])

    def parameters(self):
        params = self.p.get("parameters", {})
        if isinstance(params, list):
            params = {name(x): x for x in params if isinstance(x, dict)}
        specs = self.c.get("parameter_domains", {})
        ledger = self.math["parameters"] = {}
        if not isinstance(params, dict) or not params:
            self.issue(4, "MISSING_PARAMETERS", "Confirm values, units and tolerances", hard=False)
            params = {}
        for key in sorted(set(params) | set(many(self.c.get("required_parameters"))) | {n for n, s in specs.items() if s.get("required") is True}):
            locs = (("parameters", key), ("$", "parameter_domains", key))
            self.link(4, *locs)
            if key not in params:
                self.issue(4, "MISSING_PARAMETER", key, *locs)
                continue
            spec = specs.get(key, {})
            v, code = domain(params[key], spec) if spec else (None, "UNVERIFIED_DOMAIN")
            detail = parameter_text(key, params[key], v, spec)
            ledger[key] = dict(proposed=params[key], normalized=v, contract=spec, status=code or "pass", detail=detail)
            if code:
                self.issue(4, code, detail, *locs, hard=not code.startswith("UNVERIFIED"))

    def ethics(self):
        source = {k: v for k, v in self.p.items() if k not in ("plan_id", "version", "steps", "bookings", "cost_items")}
        text = re.sub(r"\bno (?:human|animal|bsl)(?:[/, ]+(?:human|animal|bsl))*", "", dump(source).lower())
        triggers = [label for label, rx in [
            ("IRB", r"\b(humans?|patients?|participants?|clinical|irb|consent|personal data)\b|人体|患者|个人信息|受试者"),
            ("IACUC", r"\b(rats?|mice|mouse|animals?|iacuc|rabbits?)\b|动物|小鼠|大鼠"),
            ("EHS", r"\b(ehs|hazardous|toxic|biosafety|bsl-?\d)\b|危化|有毒|生物安全") ] if re.search(rx, text)]
        rules = [self.c.get(k) for k in ("ethics_requirements", "safety_requirements") if self.c.get(k)]
        status = first(self.p, "ethics approvals approval approved compliance safety irb_status")
        authority = self.c.get("approvals")
        pid = self.meta["plan_id"]
        by_version = isinstance(authority, dict) and (pid in authority or not
                      set(authority).intersection(("status", "approved", "approval", "irb_status")))
        if by_version:
            authority = authority.get(pid)
        paths = ("ethics", "safety", "approval", "approvals", "approved", "irb_status", "compliance",
                 "hypothesis", ("$", "ethics_requirements"), ("$", "safety_requirements"))
        if by_version:
            if authority is not None:
                paths += (("$", "approvals", pid),)
        else:
            paths += (("$", "approvals"),)
        self.link(6, *paths)
        if status is None and "prose" in self.p:
            self.link(6, "prose")
            status = next((s for s in self.p["prose"].splitlines() if re.search(r"approv|ethics|IRB|IACUC|审批|伦理", s, re.I)), None)
        if any(self.p.get(k) is False for k in ("approved","irb_approved","ethics_approved","approval")):
            status = False
        raw = dump(status).lower()
        denied = (status is False or re.search(r"pending|not (yet )?approved|unapproved|denied|expired|未批|待批|未获|待审|false", raw))
        required = bool(triggers or rules or denied or authority is not None or by_version)
        granted = approval(authority) if authority is not None else False
        if required and (not granted or denied):
            scope = ", ".join(triggers) or "Applicable review"
            self.issue(6, "APPROVAL_UNVERIFIED", f"{scope} · obtain dated clearance for this version before starting", *paths,
                       hard=bool(denied or rules or authority is not None or by_version))
        elif not required and not status:
            self.issue(6, "MISSING_SAFETY_SCREEN", "Document applicability and safety review", *paths, hard=False)
        self.math["compliance"] = dict(triggers=triggers, self_report=status, contract=authority,
                                       status="unverified" if denied or not granted else "approved")

    def run(self):
        self.inventory()
        self.budget()
        self.schedule()
        self.samples()
        self.parameters()
        self.ethics()
        for msg in self.extra:
            self.issue(2, "SOURCE_UNCERTAINTY", msg, hard=False)
        for issue in self.up.get("blockers", []):
            d = issue if isinstance(issue, dict) else {"detail": issue}
            self.issue(5, d.get("code", "REVIEW_HOLD"), d.get("detail", "Reviewer hold"))
            self.issues[-1]["evidence_ids"] = d.get("evidence_ids", [])
        if self.up.get("verdict") == "infeasible" and not any(x["severity"] == "blocker" for x in self.issues):
            self.issue(5, "REVIEW_HOLD", self.up.get("reason", "Reviewer requires redesign"))
        checks = []
        updates = {x["domain"]: x for x in self.up.get("domain_checks", [])}
        for i, (field, action) in enumerate([
            ("hypothesis variables endpoint readout", "PI • specify exposure, endpoint and testable decision rule"),
            ("controls control_groups", "PI • verify comparator, controls and independent replication"),
            ("equipment materials resources_required", "Facility • confirm model, accessories, stock and delivery"),
            ("", "Manager • reconcile quotes, elapsed time, booking and sample balance"),
            ("parameters", "Method lead • match units and check permitted settings"),
            ("risks contingencies", "PI • document stop threshold, fallback and escalation"),
            ("ethics safety", "Compliance lead • confirm scope, approval record and safe stop procedure")]):
            key = DOMAINS[i]
            edit = updates.get(key, {})
            owner, action = action.split(" • ")
            if i == 3 and "required_per_arm" in self.math["samples"]:
                action += f'. Verify {self.math["samples"]["required_per_arm"]} eligible per arm and precision at the proposed target'
            action = edit.get("action") or action
            self.link(i, *field.split())
            ids = list(dict.fromkeys(self.links[i] + edit.get("evidence_ids", [])))
            text = first(self.p, field)
            if edit.get("status") == "fail":
                self.issue(i, "REVIEW_FAILED", edit.get("summary", action))
                self.issues[-1]["evidence_ids"] = ids
            related = [x for x in self.issues if x["domain"] == key]
            status = "fail" if any(x["severity"] == "blocker" for x in related) else "unverified" if related else "pass"
            if status == "pass" and (i in (0, 1, 5, 6) and edit.get("status") != "pass" or edit.get("status") == "unverified" or not ids and self.pr):
                status = "unverified"
                self.issue(i, "REVIEW_REQUIRED", action, hard=False)
                related.append(self.issues[-1])
            summary = " · ".join(x["detail"] for x in related) or "Within supplied constraints"
            if i == 4 and not related:
                summary = " · ".join(x["detail"] for x in self.math["parameters"].values()) or summary
            if i == 2 and not related:
                summary = " · ".join(x["name"] + " " + x["status"] for x in self.math["resources"]) or summary
            summary = edit.get("summary") or summary
            checks.append(dict(domain=key, status=status, summary=summary, proposed=text, evidence_ids=ids,
                               owner=edit.get("owner") or owner, action=action, findings=[x["code"] for x in related]))
        blocks = [x for x in self.issues if x["severity"] == "blocker"]
        missing = [x for x in self.issues if x["severity"] != "blocker"]
        conditions = [x["detail"] for x in missing] + many(first(self.up, "conditions conditions_for_proceeding"))
        conditions = list({dump(x): x for x in conditions}.values())
        insufficient = any(x["code"] in ("MISSING_COSTS", "MISSING_SCHEDULE", "UNKNOWN_DURATION", "MISSING_UNIT_PRICE",
                                         "UNVERIFIED_CAPACITY", "INVALID_BOOKING", "SOURCE_UNCERTAINTY") for x in missing)
        verdict = ("infeasible" if blocks else "insufficient_information" if insufficient or self.up.get("verdict") == "insufficient_information"
                   else "conditionally_feasible" if conditions else "feasible")
        return dict(self.meta, verdict=verdict, blockers=blocks, blocker_codes=list(dict.fromkeys(b["code"] for b in blocks)),
                    missing_required_info=missing, conditions=conditions, domain_checks=checks, arithmetic=self.math,
                    total_cost=self.math["budget"]["recomputed_total"], elapsed_hours=self.math["schedule"]["elapsed_hours"],
                    required_samples=self.math["samples"]["required_with_attrition"], capacity=self.math["schedule"]["capacity"])


def revision_axes(data, contracts):
    axes = {}
    for param, spec in contracts.get("parameter_domains", {}).items():
        vals = values(spec)
        params = data.get("parameters", {})
        if not vals or not isinstance(params, dict) or param not in params:
            continue
        path = "parameters." + param
        old = params[param]
        for x in vals:
            x = num(x, x)
            new = dict(old, value=x) if isinstance(old, dict) else x
            if spec.get("unit"):
                new = dict(new, unit=spec["unit"]) if isinstance(new, dict) else dict(value=x, unit=spec["unit"])
            if domain(new, spec)[1]:
                continue
            patch = {path: new}
            for target in many(spec.get("bind")):
                patch[target] = x
            axes.setdefault(path, []).append(patch)
    for key in ("revision_domains", "resource_options"):
        opts = contracts.get(key, {})
        if isinstance(opts, dict):
            for path, choices in opts.items():
                if isinstance(choices, list):
                    axes[path] = [{path: v} for v in choices]
        elif isinstance(opts, list):
            axes[key] = [p.get("changes", p) for p in opts if isinstance(p, dict)]
    opts = contracts.get("revision_options", [])
    if isinstance(opts, list):
        axes["options"] = [v.get("changes", v) for v in opts if isinstance(v, dict)]
    return [[{}] + a for a in axes.values() if a]


def canonical_edit(path, old, value, contracts):
    """Normalize whole-parameter edits. A unit-only rewrite costs zero paths."""
    if path.startswith("parameters.") and path.count(".") == 1:
        spec = contracts.get("parameter_domains", {}).get(path.split(".")[1])
        if spec:
            before, _ = domain(old, spec)
            after, _ = domain(value, spec)
            if after is not None and spec.get("unit"):
                if before == after:
                    return old
                return dict(value=after, unit=spec["unit"])
    return value


def state_key(obj):
    # Dict order and Decimal scale are immaterial. Keep boolean and numeric edits distinct.
    if isinstance(obj, dict):
        return tuple((k, state_key(v)) for k, v in sorted(obj.items()))
    if isinstance(obj, list):
        return (list, tuple(map(state_key, obj)))
    return (bool, obj) if isinstance(obj, bool) else obj


def counterfactual(plan, c, cr, update, extra, original, limit=4096):
    axes = revision_axes(plan["data"], c)
    size = math.prod(map(len, axes))
    invalid = raw = raw_pass = 0
    seen, trials, ties = {}, [], []
    # Compare the resulting data, including whole-object and dotted leaf replacements.
    roots = sorted({path.split(".")[0] for axis in axes for option in axis for path in option})
    if "declared_total_cost" in plan["data"]:
        roots.append("declared_total_cost")

    def state(data):
        return state_key({key: data.get(key) for key in roots})
    best = None
    # A previously approved scientific judgment does not clear an amended design.
    trial_update = dict(update, domain_checks=[d for d in update.get("domain_checks", []) if d.get("status") != "pass"])
    for parts in islice(product(*axes), limit):
        patch, touched = {}, set()
        try:
            for part in parts:
                for path, v in part.items():
                    if any(path == t or path.startswith(t+".") or t.startswith(path+".") for t in touched):
                        raise ValueError("overlapping edits")
                    touched.add(path)
                    if path.split(".")[0] in ("plan_id", "version", "approved", "ethics", "approval", "approvals", "compliance"):
                        raise ValueError("immutable field")
                    old = pathget(plan["data"], path.split("."))
                    new = canonical_edit(path, old, v, c)
                    if state_key(old) != state_key(new):
                        patch[path] = new
            trial = deepcopy(plan["data"])
            for path, value in patch.items():
                setpath(trial, path, value)
            key = state(trial)
            if key in seen:
                raw += 1
                raw_pass += seen[key]
                continue
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            invalid += 1
            continue
        result = Review(dict(plan, data=trial), c, cr, trial_update, extra).run() if patch else original
        if patch and "declared_total_cost" in trial and result["total_cost"] is not None and num(trial["declared_total_cost"]) != result["total_cost"]:
            trial["declared_total_cost"] = result["total_cost"]
            if num(plan["data"]["declared_total_cost"]) == result["total_cost"]:
                patch.pop("declared_total_cost", None)
            else:
                patch["declared_total_cost"] = result["total_cost"]
            result = Review(dict(plan, data=trial), c, cr, trial_update, extra).run()
        passed = not result["blockers"]
        raw += 1
        raw_pass += passed
        final_key = state(trial) if "declared_total_cost" in trial else key
        seen[key] = passed
        if final_key != key and final_key in seen:
            continue
        seen[final_key] = passed
        gaps = result["blockers"] + [x for x in result["missing_required_info"] if x["code"] != "REVIEW_REQUIRED"]
        tid = f'T{len(trials)+1}'
        record = dict(trial_id=tid, changes=patch, total_cost=result["total_cost"], elapsed_hours=result["elapsed_hours"],
                      required_samples=result["required_samples"], remaining_blockers=result["blockers"],
                      passes_hard_constraints=passed, unresolved=[x["code"] for x in gaps if x["severity"] != "blocker"])
        trials.append(record)
        rank = (len(gaps), len(patch), result["total_cost"] if result["total_cost"] is not None else D("Infinity"))
        if best is None or rank < best[0]:
            ties = []
        if best is None or rank <= best[0]:
            ties.append(dict(trial_id=tid, changes=patch))
            if best is None or (rank, dump(patch)) < (best[0], dump(best[1]["changes"])):
                best = rank, record, result, gaps

    _, chosen, result, gaps = best
    complete = size <= limit and not invalid
    verified = complete and not gaps
    search = dict(combinations=size, raw_combinations_tested=raw, raw_passing_count=raw_pass,
                  invalid_options=invalid, exhaustive=complete, distinct_states_tested=len(trials),
                  passing_states_count=sum(t["passes_hard_constraints"] for t in trials),
                  optimal_trial_id=chosen["trial_id"] if verified else None, unique_minimum=verified and len(ties)==1,
                  tied_optimal_alternatives=ties if verified and len(ties)>1 else [], trials=trials)
    if not original["blockers"]:
        return None, search
    revision = dict(chosen, status=("no_verified_revision" if gaps else "verified_minimal_revision" if complete else "candidate_feasible_revision"),
                    tested=raw, combinations=size, exhaustive=complete, invalid_options=invalid,
                    remaining_gaps=gaps, verdict=result["verdict"], conditions=result["conditions"], arithmetic=result["arithmetic"],
                    limitation="Technical edits only. Reconfirm scientific validity, amendment coverage and PI sign-off before starting.")
    return revision, search
