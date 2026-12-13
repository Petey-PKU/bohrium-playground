#!/usr/bin/env python3
"""Stage 1 Deterministic Feasibility & Resource Arithmetic Engine.

Performs read-only ingestion of /input, detects candidate plan versions (e.g., v1/v2/v3),
extracts organizer resource/price/booking/parameter contracts and scientific sources,
runs exact Decimal arithmetic solvers (budget, booking/critical-path schedule, sample
conservation, finite parameter domains, four-state resource availability, ethics/safety
compliance triggers, cross-version diffs), writes an early honest /app/output/result.json
checkpoint, and builds /app/work/audit_dossier.md for Stage 2 semantic review.
"""

from __future__ import annotations

import argparse
import datetime as _dt
from decimal import Decimal
import json
import os
import pathlib
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from audit_common import (
    SEVEN_DOMAINS,
    VALID_RESOURCE_STATES,
    append_jsonl,
    compute_text_diff_summary,
    convert_unit,
    detect_available_tools,
    extract_document,
    fmt_decimal,
    load_rules_json,
    normalize_unit_token,
    parse_case_and_contract,
    sha256_file,
    to_decimal,
    utc_now_iso,
    write_json,
)


PROSPECTIVE_BOUNDARY_NOTICE = (
    "Prospective planning boundary: Organizer resource, price, booking, and approval contracts "
    "are evaluated strictly as prospective planning constraints—not as verified live lab inventory, "
    "binding vendor quotes, completed institutional approvals, or measured future experimental outcomes. "
    "Actual scientific sources and input documents serve as factual ground truth."
)


def _walk_input_files(input_dir: pathlib.Path) -> Tuple[List[pathlib.Path], List[Dict[str, Any]]]:
    files: List[pathlib.Path] = []
    dir_exceptions: List[Dict[str, Any]] = []

    def on_err(err: OSError) -> None:
        dir_exceptions.append({
            "error_code": "ERR_DIR_PERMISSION_DENIED" if isinstance(err, PermissionError) else "ERR_DIR_WALK",
            "path": str(getattr(err, "filename", "")),
            "detail": str(err),
            "recovery_action": "Grant read/execute permission on the inaccessible directory and re-run.",
        })

    for root, dirs, fnames in os.walk(input_dir, topdown=True, onerror=on_err, followlinks=False):
        dirs.sort()
        fnames.sort()
        root_p = pathlib.Path(root)
        for fn in fnames:
            files.append(root_p / fn)
    return files, dir_exceptions


def _classify_doc_role(rel_path: str, doc: Dict[str, Any]) -> str:
    low = rel_path.lower()
    if low == "case.json":
        return "case_spec"
    if low == "task.md":
        return "task_spec"
    if doc["parse_status"] in ("unreadable", "error", "scanned_or_no_text"):
        return "unreadable_or_corrupt"
    if any(k in low for k in ("plan", "protocol", "proposal", "candidate", "version", "v1", "v2", "v3", "方案")):
        return "candidate_plan"
    if any(k in low for k in ("contract", "resource", "price", "budget", "booking", "calendar", "inventory", "catalog", "equipment", "quote", "constraint", "domain", "参数", "资源", "预算", "预约", "设备")):
        return "resource_price_booking_contract"
    if any(k in low for k in ("sop", "ethic", "irb", "iacuc", "safety", "biosafety", "ehs", "policy", "compliance", "伦理", "安全")):
        return "sop_or_ethics_policy"
    if any(k in low for k in ("paper", "source", "literature", "ref", "article", "manuscript", "doi", "pmid", "文献", "论文")) or doc["sniff"]["detected_type"] == "pdf":
        return "scientific_source"
    if doc["tables"]:
        return "data_table"
    return "supporting_document"


def _extract_version_tag(name: str, fallback_idx: int) -> Tuple[str, int]:
    m = re.search(r"(?:^|[_\-\s./])v(?:er(?:sion)?)?[_\-\s]?(\d+)", name, re.IGNORECASE)
    if m:
        num = int(m.group(1))
        return f"v{num}", num
    m2 = re.search(r"(?:rev|revision|iter|plan|candidate)[_\-\s]?(\d+)", name, re.IGNORECASE)
    if m2:
        num = int(m2.group(1))
        return f"v{num}", num
    return f"v{fallback_idx}", fallback_idx


def _parse_iso_datetime(val: Any) -> Optional[_dt.datetime]:
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    s_clean = s.replace("Z", "+00:00")
    for fmt in (
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            dt = _dt.datetime.strptime(s_clean, fmt)
            return dt.replace(tzinfo=None)
        except ValueError:
            continue
    try:
        return _dt.datetime.fromisoformat(s_clean).replace(tzinfo=None)
    except Exception:
        return None


def _discover_contracts(case_json: Dict[str, Any], docs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Consolidate resource, price, booking, sample, parameter-domain, and ethics contracts."""
    contracts: Dict[str, Any] = {
        "budget_cap": None,
        "budget_currency": None,
        "deadline_days": None,
        "deadline_date": None,
        "start_date": None,
        "resources": {},        # name_lower -> spec dict
        "pricing": {},          # item_lower -> price dict
        "existing_bookings": [],
        "booking_windows": {},
        "parameter_domains": {},  # param_lower -> domain dict
        "sample_supply": {},
        "ethics_requirements": [],
        "contract_sources": [],
    }

    def ingest_dict(obj: Dict[str, Any], source_label: str) -> None:
        if not isinstance(obj, dict):
            return
        found_any = False

        # Budget cap
        for bk in ("budget_cap", "max_budget", "budget_limit", "total_budget", "budget"):
            bv = obj.get(bk)
            if isinstance(bv, dict):
                amt = to_decimal(bv.get("amount") or bv.get("max") or bv.get("limit") or bv.get("value"))
                if amt is not None:
                    contracts["budget_cap"] = amt
                    contracts["budget_currency"] = bv.get("currency") or bv.get("unit") or contracts["budget_currency"]
                    found_any = True
            else:
                amt = to_decimal(bv)
                if amt is not None:
                    contracts["budget_cap"] = amt
                    found_any = True
        if obj.get("currency") and not contracts["budget_currency"]:
            contracts["budget_currency"] = str(obj["currency"])

        # Deadline / schedule window
        for dk in ("deadline_days", "max_days", "max_duration_days", "timeline_limit_days", "project_window_days"):
            dv = to_decimal(obj.get(dk))
            if dv is not None:
                contracts["deadline_days"] = dv
                found_any = True
        for dk in ("deadline_date", "end_date", "project_deadline"):
            if isinstance(obj.get(dk), str) and obj.get(dk):
                contracts["deadline_date"] = obj[dk]
                found_any = True
        for sk in ("start_date", "project_start_date"):
            if isinstance(obj.get(sk), str) and obj.get(sk):
                contracts["start_date"] = obj[sk]
                found_any = True

        # Resources / Equipment / Materials / Inventory
        for rk in ("resources", "equipment", "instruments", "inventory", "materials", "reagents", "resource_contract", "resource_inventory"):
            rv = obj.get(rk)
            if isinstance(rv, list):
                for item in rv:
                    if isinstance(item, dict):
                        name = str(item.get("id") or item.get("name") or item.get("equipment") or item.get("item") or "").strip()
                        if name:
                            rec = dict(item)
                            rec["_source"] = source_label
                            contracts["resources"][name.lower()] = rec
                            if item.get("name") and str(item["name"]).lower() != name.lower():
                                contracts["resources"][str(item["name"]).lower()] = rec
                            found_any = True
            elif isinstance(rv, dict):
                # Could be nested contract or name -> spec map
                if any(sub in rv for sub in ("equipment", "materials", "reagents", "pricing", "bookings", "budget_cap")):
                    ingest_dict(rv, source_label)
                else:
                    for k, v in rv.items():
                        if isinstance(v, dict):
                            rec = dict(v)
                            rec.setdefault("name", k)
                            rec["_source"] = source_label
                            contracts["resources"][k.lower()] = rec
                            found_any = True

        # Pricing / Price catalog
        for pk in ("pricing", "price_list", "prices", "price_contract", "unit_prices", "cost_table", "rates"):
            pv = obj.get(pk)
            if isinstance(pv, list):
                for item in pv:
                    if isinstance(item, dict):
                        name = str(item.get("id") or item.get("item") or item.get("name") or item.get("resource") or "").strip()
                        if name:
                            rec = dict(item)
                            rec["_source"] = source_label
                            contracts["pricing"][name.lower()] = rec
                            found_any = True
            elif isinstance(pv, dict):
                for k, v in pv.items():
                    if isinstance(v, dict):
                        rec = dict(v)
                        rec.setdefault("name", k)
                        rec["_source"] = source_label
                        contracts["pricing"][k.lower()] = rec
                        found_any = True
                    elif to_decimal(v) is not None:
                        contracts["pricing"][k.lower()] = {"name": k, "unit_price": str(v), "_source": source_label}
                        found_any = True

        # Bookings / Calendar
        for bk in ("bookings", "existing_bookings", "booking_calendar", "reservations", "booking_contract", "equipment_bookings"):
            bv = obj.get(bk)
            if isinstance(bv, list):
                for b in bv:
                    if isinstance(b, dict):
                        rec = dict(b)
                        rec["_source"] = source_label
                        contracts["existing_bookings"].append(rec)
                        found_any = True
            elif isinstance(bv, dict):
                if isinstance(bv.get("existing_bookings"), list):
                    for b in bv["existing_bookings"]:
                        if isinstance(b, dict):
                            rec = dict(b)
                            rec["_source"] = source_label
                            contracts["existing_bookings"].append(rec)
                            found_any = True
                if isinstance(bv.get("windows"), dict):
                    contracts["booking_windows"].update(bv["windows"])
                    found_any = True
                elif isinstance(bv.get("equipment_windows"), dict):
                    contracts["booking_windows"].update(bv["equipment_windows"])
                    found_any = True

        # Parameter domains
        for pdk in ("parameter_domains", "finite_parameter_domains", "parameter_bounds", "parameter_constraints", "allowed_parameters"):
            pdv = obj.get(pdk)
            if isinstance(pdv, dict):
                for k, v in pdv.items():
                    if isinstance(v, dict):
                        rec = dict(v)
                        rec.setdefault("parameter", k)
                        rec["_source"] = source_label
                        contracts["parameter_domains"][k.lower()] = rec
                        found_any = True
                    elif isinstance(v, list):
                        contracts["parameter_domains"][k.lower()] = {
                            "parameter": k, "allowed_values": v, "_source": source_label
                        }
                        found_any = True
            elif isinstance(pdv, list):
                for item in pdv:
                    if isinstance(item, dict):
                        pname = str(item.get("parameter") or item.get("name") or item.get("id") or "").strip()
                        if pname:
                            rec = dict(item)
                            rec["_source"] = source_label
                            contracts["parameter_domains"][pname.lower()] = rec
                            found_any = True

        # Sample supply
        for sk in ("sample_supply", "samples", "available_samples", "sample_constraints", "sample_inventory"):
            sv = obj.get(sk)
            if isinstance(sv, dict):
                contracts["sample_supply"].update(sv)
                contracts["sample_supply"]["_source"] = source_label
                found_any = True

        # Ethics / Safety requirements
        for ek in ("ethics", "ethics_requirements", "safety_requirements", "compliance", "approvals"):
            ev = obj.get(ek)
            if isinstance(ev, list):
                for item in ev:
                    contracts["ethics_requirements"].append({"item": item, "_source": source_label})
                    found_any = True
            elif isinstance(ev, dict):
                contracts["ethics_requirements"].append({"item": ev, "_source": source_label})
                found_any = True

        # Recurse into explicit contract sub-objects AND arbitrary single-level nested dicts (depth <= 3)
        for subk in (
            "contracts", "constraints", "prospective_contracts", "organizer_contracts",
            "lab_constraints", "workorder", "scenario", "environment", "facility",
            "catalog", "budget_contract", "schedule_contract", "resource_profile",
        ):
            if isinstance(obj.get(subk), dict):
                ingest_dict(obj[subk], f"{source_label}#{subk}")

        if found_any and source_label not in contracts["contract_sources"]:
            contracts["contract_sources"].append(source_label)

    ingest_dict(case_json, "case.json")
    for doc in docs:
        if doc["rel_path"] == "case.json":
            continue
        if isinstance(doc.get("parsed_json"), dict):
            if doc["role"] != "candidate_plan":
                ingest_dict(doc["parsed_json"], doc["rel_path"])
        # Parse CSV, XLSX, AND Markdown tables from any non-plan contract/supporting file
        if doc["tables"] and doc["role"] != "candidate_plan":
            for tbl in doc["tables"]:
                rows = tbl.get("rows") or []
                if len(rows) < 2:
                    continue
                headers = [h.strip().lower() for h in rows[0]]
                for ridx, row in enumerate(rows[1:], 2):
                    if len(row) != len(headers):
                        continue
                    rmap = dict(zip(headers, [c.strip() for c in row]))
                    rmap["_source"] = f"{doc['rel_path']}#{tbl.get('sheet', 'tbl')}:row:{ridx}"
                    if any(h in headers for h in ("unit_price", "price", "hourly_rate", "rate", "cost")):
                        key = rmap.get("item") or rmap.get("name") or rmap.get("resource") or rmap.get("equipment") or rmap.get("id") or ""
                        if key:
                            contracts["pricing"][key.lower()] = rmap
                    if any(h in headers for h in ("status", "availability", "lead_time_days", "equipment", "resource")):
                        key = rmap.get("equipment") or rmap.get("resource") or rmap.get("name") or rmap.get("item") or rmap.get("id") or ""
                        if key:
                            contracts["resources"].setdefault(key.lower(), {}).update(rmap)
                    if any(h in headers for h in ("min", "max", "min_value", "max_value", "allowed_values")) and any(h in headers for h in ("parameter", "param", "name")):
                        key = rmap.get("parameter") or rmap.get("param") or rmap.get("name") or ""
                        if key:
                            contracts["parameter_domains"][key.lower()] = rmap
                    if any(h in headers for h in ("start", "start_time", "start_day")) and any(h in headers for h in ("end", "end_time", "end_day")) and any(h in headers for h in ("equipment", "resource", "instrument")):
                        contracts["existing_bookings"].append(rmap)

    return contracts


def _discover_candidate_plans(case_json: Dict[str, Any], docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Discover all versioned candidate plans (e.g., 3 versioned plans per case) from case.json or files."""
    plans: List[Dict[str, Any]] = []
    seen_ids = set()

    # 1. Structured plans inside case.json
    for pk in ("candidate_plans", "plans", "versioned_plans", "plan_versions", "proposals", "variants"):
        pv = case_json.get(pk)
        if isinstance(pv, list):
            for idx, item in enumerate(pv, 1):
                if isinstance(item, dict):
                    pid = str(item.get("plan_id") or item.get("id") or item.get("version") or item.get("name") or f"plan_v{idx}")
                    vtag, vnum = _extract_version_tag(str(item.get("version") or pid), idx)
                    if pid in seen_ids:
                        continue
                    seen_ids.add(pid)
                    plans.append({
                        "plan_id": pid,
                        "plan_version": vtag,
                        "version_order": vnum,
                        "title": str(item.get("title") or item.get("name") or pid),
                        "source_file": f"case.json#{pk}[{idx-1}]",
                        "structured": item,
                        "raw_text": json.dumps(item, ensure_ascii=False, indent=2),
                    })
        elif isinstance(pv, dict):
            for idx, (k, item) in enumerate(pv.items(), 1):
                if isinstance(item, dict):
                    vtag, vnum = _extract_version_tag(str(item.get("version") or k), idx)
                    if k in seen_ids:
                        continue
                    seen_ids.add(k)
                    plans.append({
                        "plan_id": str(k),
                        "plan_version": vtag,
                        "version_order": vnum,
                        "title": str(item.get("title") or item.get("name") or k),
                        "source_file": f"case.json#{pk}.{k}",
                        "structured": item,
                        "raw_text": json.dumps(item, ensure_ascii=False, indent=2),
                    })

    # 2. Separate plan files in /input
    for idx, doc in enumerate(docs, 1):
        if doc["role"] != "candidate_plan":
            continue
        stem = pathlib.Path(doc["rel_path"]).stem
        vtag, vnum = _extract_version_tag(doc["rel_path"], len(plans) + 1)
        pid = stem
        if isinstance(doc.get("parsed_json"), dict):
            pj = doc["parsed_json"]
            pid = str(pj.get("plan_id") or pj.get("id") or stem)
            if pid in seen_ids:
                continue
            seen_ids.add(pid)
            plans.append({
                "plan_id": pid,
                "plan_version": str(pj.get("version") or vtag),
                "version_order": vnum,
                "title": str(pj.get("title") or pj.get("name") or pid),
                "source_file": doc["rel_path"],
                "structured": pj,
                "raw_text": doc["text"],
            })
        else:
            if pid in seen_ids:
                continue
            seen_ids.add(pid)
            plans.append({
                "plan_id": pid,
                "plan_version": vtag,
                "version_order": vnum,
                "title": stem,
                "source_file": doc["rel_path"],
                "structured": {},
                "raw_text": doc["text"],
            })

    # 3. Fallback: if no separate plan found, check if task.md or a primary markdown contains versioned headings
    if not plans:
        for doc in docs:
            if doc["rel_path"] in ("case.json",):
                continue
            if doc["text"] and re.search(r"(?:^|\n)#{1,3}\s*(?:Plan|Candidate|Version|方案)\s*[A-Za-z0-9._-]+", doc["text"], re.IGNORECASE):
                parts = re.split(r"(?=(?:^|\n)#{1,3}\s*(?:Plan|Candidate|Version|方案)\s*[A-Za-z0-9._-]+)", doc["text"], flags=re.IGNORECASE)
                for p in parts:
                    p_strip = p.strip()
                    if not p_strip:
                        continue
                    first = p_strip.splitlines()[0]
                    m = re.match(r"^#{1,3}\s*(.+)$", first)
                    if m and re.search(r"(?:Plan|Candidate|Version|方案)", m.group(1), re.IGNORECASE):
                        title = m.group(1).strip()
                        vtag, vnum = _extract_version_tag(title, len(plans) + 1)
                        pid = re.sub(r"[^A-Za-z0-9_.-]+", "_", title).strip("_")[:48] or f"plan_{vtag}"
                        if pid not in seen_ids:
                            seen_ids.add(pid)
                            plans.append({
                                "plan_id": pid,
                                "plan_version": vtag,
                                "version_order": vnum,
                                "title": title,
                                "source_file": doc["rel_path"],
                                "structured": {},
                                "raw_text": p_strip,
                            })

    if not plans:
        plans.append({
            "plan_id": "primary_plan",
            "plan_version": "v1",
            "version_order": 1,
            "title": "Primary Experimental Plan (from case input)",
            "source_file": "case.json" if case_json else "task.md",
            "structured": case_json if isinstance(case_json, dict) else {},
            "raw_text": json.dumps(case_json, ensure_ascii=False, indent=2) if case_json else "",
        })

    plans.sort(key=lambda x: (x["version_order"], x["plan_id"]))
    return plans


def _classify_resource_four_state(spec: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    if not spec:
        return "unverified_missing_spec", "Not found in organizer resource contract; absent != available."
    raw_state = str(
        spec.get("status")
        or spec.get("availability")
        or spec.get("state")
        or ""
    ).strip().lower()
    mapping = {
        "available": "available",
        "in_stock": "available",
        "ready": "available",
        "owned": "available",
        "installed": "available",
        "已具备": "available",
        "可用": "available",
        "outsourceable": "outsourceable",
        "external": "outsourceable",
        "cro": "outsourceable",
        "core_facility": "outsourceable",
        "可外协": "outsourceable",
        "外协": "outsourceable",
        "procurement_needed": "procurement_needed",
        "to_purchase": "procurement_needed",
        "order_required": "procurement_needed",
        "purchase": "procurement_needed",
        "backorder": "procurement_needed",
        "需采购": "procurement_needed",
        "采购": "procurement_needed",
        "unavailable": "unavailable",
        "broken": "unavailable",
        "decommissioned": "unavailable",
        "out_of_service": "unavailable",
        "prohibited": "unavailable",
        "不具备": "unavailable",
        "不可用": "unavailable",
    }
    if raw_state in mapping:
        return mapping[raw_state], f"Explicit contract status '{raw_state}'."
    if spec.get("available") is True:
        return "available", "Contract available=true."
    if spec.get("available") is False:
        if spec.get("outsourceable") or spec.get("external_vendor"):
            return "outsourceable", "Unavailable in-house but contract marks outsourceable."
        if spec.get("purchasable") or spec.get("lead_time_days") is not None:
            return "procurement_needed", "Unavailable in-house; procurement lead time present."
        return "unavailable", "Contract available=false without procurement/outsourcing path."
    return "unverified_missing_spec", "Contract entry lacks explicit availability status."


def _audit_plan_budget(plan: Dict[str, Any], contracts: Dict[str, Any]) -> Dict[str, Any]:
    st = plan.get("structured") or {}
    items = (
        st.get("cost_items")
        or st.get("budget_items")
        or st.get("line_items")
        or st.get("expenses")
        or st.get("resources_required")
        or []
    )
    if isinstance(st.get("budget"), dict) and not items:
        items = st["budget"].get("items") or st["budget"].get("line_items") or []

    ledger: List[Dict[str, Any]] = []
    computed_total = Decimal("0")
    missing_price_items: List[str] = []
    currency_set = set()
    if contracts.get("budget_currency"):
        currency_set.add(str(contracts["budget_currency"]).upper())

    if isinstance(items, list):
        for idx, it in enumerate(items, 1):
            if not isinstance(it, dict):
                continue
            name = str(it.get("item") or it.get("name") or it.get("resource") or it.get("equipment") or f"item_{idx}")
            qty = to_decimal(it.get("quantity") if it.get("quantity") is not None else (it.get("qty") if it.get("qty") is not None else it.get("hours")))
            unit_price = to_decimal(it.get("unit_price") if it.get("unit_price") is not None else (it.get("hourly_rate") if it.get("hourly_rate") is not None else it.get("rate")))
            flat_cost = to_decimal(it.get("cost") if it.get("cost") is not None else it.get("subtotal"))
            price_source = "plan_item"

            # Look up organizer price contract if unit_price missing (or verify discrepancy)
            c_price_rec = contracts["pricing"].get(name.lower()) or contracts["resources"].get(name.lower())
            contract_unit_price = None
            if isinstance(c_price_rec, dict):
                contract_unit_price = to_decimal(
                    c_price_rec.get("unit_price")
                    if c_price_rec.get("unit_price") is not None
                    else (c_price_rec.get("hourly_rate") if c_price_rec.get("hourly_rate") is not None else c_price_rec.get("price"))
                )
            price_discrepancy = None
            if contract_unit_price is not None:
                if unit_price is None:
                    unit_price = contract_unit_price
                    price_source = f"contract:{c_price_rec.get('_source', 'pricing')}"
                elif unit_price != contract_unit_price:
                    price_discrepancy = {
                        "plan_unit_price": fmt_decimal(unit_price),
                        "contract_unit_price": fmt_decimal(contract_unit_price),
                        "note": "Plan unit price differs from organizer price contract; contract price used for authoritative check.",
                    }
                    unit_price = contract_unit_price
                    price_source = f"contract_override:{c_price_rec.get('_source', 'pricing')}"

            curr = it.get("currency") or (c_price_rec.get("currency") if isinstance(c_price_rec, dict) else None)
            if curr:
                currency_set.add(str(curr).upper())

            subtotal: Optional[Decimal] = None
            formula = ""
            if qty is not None and unit_price is not None:
                subtotal = qty * unit_price
                formula = f"{fmt_decimal(qty)} * {fmt_decimal(unit_price)} = {fmt_decimal(subtotal)}"
            elif flat_cost is not None:
                subtotal = flat_cost
                formula = f"flat_cost = {fmt_decimal(subtotal)}"
            else:
                missing_price_items.append(name)

            if subtotal is not None:
                computed_total += subtotal

            ledger.append({
                "name": name,
                "quantity": fmt_decimal(qty) if qty is not None else None,
                "unit_price": fmt_decimal(unit_price) if unit_price is not None else None,
                "price_source": price_source,
                "subtotal": fmt_decimal(subtotal) if subtotal is not None else None,
                "formula": formula,
                "declared_subtotal": fmt_decimal(flat_cost) if flat_cost is not None else None,
                "subtotal_mismatch": (
                    flat_cost is not None and subtotal is not None and flat_cost != subtotal
                ),
                "price_discrepancy": price_discrepancy,
            })

    # Overhead / contingency if declared
    overhead_pct = to_decimal(st.get("overhead_pct") or st.get("contingency_pct"))
    overhead_amt = Decimal("0")
    if overhead_pct is not None and ledger:
        rate = overhead_pct / Decimal("100") if overhead_pct > Decimal("1") else overhead_pct
        overhead_amt = computed_total * rate
        computed_total += overhead_amt

    declared_total = to_decimal(
        st.get("declared_total_cost")
        or st.get("total_cost")
        or st.get("estimated_cost")
        or (st.get("budget", {}).get("total") if isinstance(st.get("budget"), dict) else None)
    )
    budget_cap = contracts.get("budget_cap")
    if budget_cap is None:
        budget_cap = to_decimal(st.get("budget_cap"))

    issues: List[Dict[str, Any]] = []
    if len(currency_set) > 1:
        issues.append({
            "code": "MULTI_CURRENCY_UNRECONCILED",
            "severity": "blocker",
            "detail": f"Multiple currencies detected without explicit FX rate: {sorted(currency_set)}",
        })
    if missing_price_items:
        issues.append({
            "code": "MISSING_UNIT_PRICE",
            "severity": "missing_prerequisite",
            "detail": f"Missing unit price/cost for items (never assumed $0): {missing_price_items}",
        })
    for row in ledger:
        if row.get("subtotal_mismatch"):
            issues.append({
                "code": "LINE_SUBTOTAL_ARITHMETIC_MISMATCH",
                "severity": "blocker",
                "detail": f"Item '{row['name']}': declared {row['declared_subtotal']} vs recomputed {row['subtotal']} ({row['formula']})",
            })
        if row.get("price_discrepancy"):
            issues.append({
                "code": "CONTRACT_PRICE_CONFLICT",
                "severity": "warning",
                "detail": f"Item '{row['name']}': {row['price_discrepancy']['note']} ({row['price_discrepancy']['plan_unit_price']} vs {row['price_discrepancy']['contract_unit_price']})",
            })
    if declared_total is not None and ledger and declared_total != computed_total:
        issues.append({
            "code": "PLAN_TOTAL_ARITHMETIC_MISMATCH",
            "severity": "blocker",
            "detail": f"Plan declared total {fmt_decimal(declared_total)} != recomputed Decimal sum {fmt_decimal(computed_total)}.",
        })
    surplus: Optional[Decimal] = None
    if budget_cap is not None and (ledger or declared_total is not None):
        effective_total = computed_total if ledger else declared_total
        assert effective_total is not None
        surplus = budget_cap - effective_total
        if surplus < Decimal("0"):
            issues.append({
                "code": "BUDGET_EXCEEDED",
                "severity": "blocker",
                "detail": f"Recomputed cost {fmt_decimal(effective_total)} exceeds budget cap {fmt_decimal(budget_cap)} by {fmt_decimal(-surplus)}.",
            })

    return {
        "line_items_count": len(ledger),
        "line_items": ledger,
        "overhead_amount": fmt_decimal(overhead_amt) if overhead_amt else "0",
        "recomputed_total": fmt_decimal(computed_total) if ledger else None,
        "declared_total": fmt_decimal(declared_total) if declared_total is not None else None,
        "budget_cap": fmt_decimal(budget_cap) if budget_cap is not None else None,
        "surplus_or_deficit": fmt_decimal(surplus) if surplus is not None else None,
        "currencies": sorted(currency_set),
        "issues": issues,
        "status": (
            "fail" if any(i["severity"] == "blocker" for i in issues)
            else "missing_prerequisite" if (not ledger and declared_total is None) or missing_price_items
            else "pass"
        ),
    }


def _audit_plan_schedule_and_bookings(plan: Dict[str, Any], contracts: Dict[str, Any]) -> Dict[str, Any]:
    st = plan.get("structured") or {}
    steps = st.get("steps") or st.get("schedule") or st.get("timeline") or []
    plan_bookings = st.get("bookings") or st.get("equipment_bookings") or []
    issues: List[Dict[str, Any]] = []

    # 1. Step duration & lead-time critical-path accounting
    total_equip_h = Decimal("0")
    total_hands_on_h = Decimal("0")
    total_wait_h = Decimal("0")
    total_turnaround_h = Decimal("0")
    max_end_day = Decimal("0")
    serial_days = Decimal("0")
    step_records: List[Dict[str, Any]] = []

    # Max procurement / ethics lead times required before dependent steps
    max_proc_lead_days = Decimal("0")
    for req in (st.get("resources_required") or st.get("equipment_required") or st.get("cost_items") or []):
        if isinstance(req, dict):
            rname = str(req.get("equipment") or req.get("resource") or req.get("name") or req.get("item") or "").lower()
            spec = contracts["resources"].get(rname)
            if isinstance(spec, dict):
                lt = to_decimal(spec.get("lead_time_days") or spec.get("procurement_days"))
                state, _ = _classify_resource_four_state(spec)
                if state == "procurement_needed" and lt is not None and lt > max_proc_lead_days:
                    max_proc_lead_days = lt

    if isinstance(steps, list):
        for idx, s in enumerate(steps, 1):
            if not isinstance(s, dict):
                continue
            sid = str(s.get("step_id") or s.get("id") or s.get("name") or f"step_{idx}")
            eh = to_decimal(s.get("equipment_hours") or s.get("instrument_hours")) or Decimal("0")
            hh = to_decimal(s.get("hands_on_hours") or s.get("labor_hours")) or Decimal("0")
            wh = to_decimal(s.get("wait_hours") or s.get("incubation_hours")) or Decimal("0")
            th = to_decimal(s.get("turnaround_hours") or s.get("assay_turnaround_hours")) or Decimal("0")
            dur_d = to_decimal(s.get("duration_days"))
            if dur_d is None:
                dur_h = to_decimal(s.get("duration_hours"))
                if dur_h is not None:
                    dur_d = dur_h / Decimal("24")
                elif (eh + hh + wh + th) > Decimal("0"):
                    dur_d = (eh + hh + wh + th) / Decimal("24")
            s_day = to_decimal(s.get("start_day"))
            e_day = to_decimal(s.get("end_day"))
            if s_day is not None and e_day is not None:
                if e_day < s_day:
                    issues.append({
                        "code": "NEGATIVE_STEP_INTERVAL",
                        "severity": "blocker",
                        "detail": f"Step '{sid}' has end_day ({fmt_decimal(e_day)}) < start_day ({fmt_decimal(s_day)}).",
                    })
                if e_day > max_end_day:
                    max_end_day = e_day
            elif dur_d is not None:
                serial_days += dur_d

            # Check if step uses a procurement-gated resource before lead_time_days
            req_res = s.get("resource") or s.get("equipment") or s.get("reagent")
            if req_res and s_day is not None:
                spec = contracts["resources"].get(str(req_res).lower())
                if isinstance(spec, dict):
                    state, _ = _classify_resource_four_state(spec)
                    lt = to_decimal(spec.get("lead_time_days"))
                    if state == "procurement_needed" and lt is not None and s_day < lt:
                        issues.append({
                            "code": "LEAD_TIME_GATING_VIOLATION",
                            "severity": "blocker",
                            "detail": f"Step '{sid}' starts on day {fmt_decimal(s_day)}, before '{req_res}' procurement lead time ({fmt_decimal(lt)} days).",
                        })

            total_equip_h += eh
            total_hands_on_h += hh
            total_wait_h += wh
            total_turnaround_h += th
            step_records.append({
                "step_id": sid,
                "start_day": fmt_decimal(s_day) if s_day is not None else None,
                "end_day": fmt_decimal(e_day) if e_day is not None else None,
                "duration_days": fmt_decimal(dur_d) if dur_d is not None else None,
                "equipment_hours": fmt_decimal(eh),
                "hands_on_hours": fmt_decimal(hh),
                "wait_hours": fmt_decimal(wh),
                "turnaround_hours": fmt_decimal(th),
            })

    # 2. Booking overlap detection against organizer existing_bookings
    booking_conflicts: List[Dict[str, Any]] = []
    if isinstance(plan_bookings, list):
        for pb in plan_bookings:
            if not isinstance(pb, dict):
                continue
            eq = str(pb.get("equipment") or pb.get("resource") or pb.get("instrument") or "").strip().lower()
            p_start = _parse_iso_datetime(pb.get("start") or pb.get("start_time") or pb.get("date"))
            p_end = _parse_iso_datetime(pb.get("end") or pb.get("end_time"))
            p_sday = to_decimal(pb.get("start_day"))
            p_eday = to_decimal(pb.get("end_day"))

            if p_start and p_end and p_end <= p_start:
                issues.append({
                    "code": "INVALID_BOOKING_WINDOW",
                    "severity": "blocker",
                    "detail": f"Booking for '{eq}' has end ({pb.get('end')}) <= start ({pb.get('start')}).",
                })

            for eb in contracts.get("existing_bookings", []):
                e_eq = str(eb.get("equipment") or eb.get("resource") or eb.get("instrument") or "").strip().lower()
                if not eq or not e_eq or eq != e_eq:
                    continue
                e_start = _parse_iso_datetime(eb.get("start") or eb.get("start_time"))
                e_end = _parse_iso_datetime(eb.get("end") or eb.get("end_time"))
                e_sday = to_decimal(eb.get("start_day"))
                e_eday = to_decimal(eb.get("end_day"))

                if p_start and p_end and e_start and e_end:
                    if p_start < e_end and e_start < p_end:
                        conflict = {
                            "equipment": eq,
                            "plan_slot": [pb.get("start"), pb.get("end")],
                            "existing_booking": [eb.get("start"), eb.get("end")],
                            "existing_owner": eb.get("owner") or eb.get("project") or "existing_reservation",
                            "source": eb.get("_source", "booking_contract"),
                        }
                        booking_conflicts.append(conflict)
                        issues.append({
                            "code": "BOOKING_CONFLICT_OVERLAP",
                            "severity": "blocker",
                            "detail": f"Equipment '{eq}' slot {conflict['plan_slot']} overlaps existing booking {conflict['existing_booking']} ({conflict['existing_owner']}).",
                        })
                elif p_sday is not None and p_eday is not None and e_sday is not None and e_eday is not None:
                    if p_sday < e_eday and e_sday < p_eday:
                        conflict = {
                            "equipment": eq,
                            "plan_days": [fmt_decimal(p_sday), fmt_decimal(p_eday)],
                            "existing_days": [fmt_decimal(e_sday), fmt_decimal(e_eday)],
                            "existing_owner": eb.get("owner") or eb.get("project") or "existing_reservation",
                        }
                        booking_conflicts.append(conflict)
                        issues.append({
                            "code": "BOOKING_CONFLICT_OVERLAP",
                            "severity": "blocker",
                            "detail": f"Equipment '{eq}' days {conflict['plan_days']} overlap existing reservation {conflict['existing_days']}.",
                        })

    # 3. Critical-path total duration (true CPM DAG if depends_on present!) vs deadline
    cpm_makespan: Optional[Decimal] = None
    if isinstance(steps, list) and any(isinstance(s, dict) and (s.get("depends_on") or s.get("after")) for s in steps):
        step_map: Dict[str, Dict[str, Any]] = {}
        for idx, s in enumerate(steps, 1):
            if not isinstance(s, dict):
                continue
            sid = str(s.get("step_id") or s.get("id") or s.get("name") or f"step_{idx}")
            dur = to_decimal(s.get("duration_days"))
            if dur is None:
                dh = to_decimal(s.get("duration_hours"))
                if dh is not None:
                    dur = dh / Decimal("24")
                else:
                    s_d, e_d = to_decimal(s.get("start_day")), to_decimal(s.get("end_day"))
                    dur = (e_d - s_d) if (s_d is not None and e_d is not None and e_d >= s_d) else Decimal("0")
            deps = s.get("depends_on") or s.get("after") or []
            if isinstance(deps, str):
                deps = [deps]
            req_res = s.get("resource") or s.get("equipment") or s.get("reagent")
            res_lt = Decimal("0")
            if req_res:
                spec = contracts["resources"].get(str(req_res).lower())
                if isinstance(spec, dict):
                    st_r, _ = _classify_resource_four_state(spec)
                    lt_v = to_decimal(spec.get("lead_time_days"))
                    if st_r == "procurement_needed" and lt_v is not None:
                        res_lt = lt_v
            step_map[sid] = {"dur": dur, "deps": [str(d) for d in deps], "min_start": res_lt}

        ef_cache: Dict[str, Decimal] = {}
        visiting: set[str] = set()

        def calc_ef(sid: str) -> Decimal:
            if sid in ef_cache:
                return ef_cache[sid]
            if sid in visiting:
                issues.append({"code": "SCHEDULE_DEPENDENCY_CYCLE", "severity": "blocker", "detail": f"Circular dependency involving step '{sid}'."})
                return Decimal("0")
            visiting.add(sid)
            info = step_map.get(sid)
            if not info:
                visiting.remove(sid)
                return Decimal("0")
            es = info["min_start"]
            for dep in info["deps"]:
                dep_ef = calc_ef(dep)
                if dep_ef > es:
                    es = dep_ef
            ef = es + info["dur"]
            visiting.remove(sid)
            ef_cache[sid] = ef
            return ef

        for sid in step_map:
            calc_ef(sid)
        if ef_cache:
            cpm_makespan = max(ef_cache.values())

    effective_days = max(
        x for x in (
            cpm_makespan if cpm_makespan is not None else Decimal("0"),
            max_end_day,
            (serial_days + max_proc_lead_days) if (cpm_makespan is None and max_end_day == Decimal("0")) else Decimal("0"),
        )
    )
    deadline_days = contracts.get("deadline_days")
    if deadline_days is None:
        deadline_days = to_decimal(st.get("deadline_days"))
    if deadline_days is not None and effective_days > Decimal("0") and effective_days > deadline_days:
        issues.append({
            "code": "DEADLINE_EXCEEDED",
            "severity": "blocker",
            "detail": f"Critical-path duration {fmt_decimal(effective_days)} days exceeds deadline {fmt_decimal(deadline_days)} days by {fmt_decimal(effective_days - deadline_days)} days.",
        })

    return {
        "steps_count": len(step_records),
        "steps": step_records,
        "totals_hours": {
            "equipment_hours": fmt_decimal(total_equip_h),
            "hands_on_hours": fmt_decimal(total_hands_on_h),
            "wait_hours": fmt_decimal(total_wait_h),
            "turnaround_hours": fmt_decimal(total_turnaround_h),
        },
        "max_procurement_lead_days": fmt_decimal(max_proc_lead_days),
        "effective_critical_path_days": fmt_decimal(effective_days) if effective_days > Decimal("0") else None,
        "deadline_days": fmt_decimal(deadline_days) if deadline_days is not None else None,
        "booking_conflicts": booking_conflicts,
        "issues": issues,
        "status": (
            "fail" if any(i["severity"] == "blocker" for i in issues)
            else "missing_prerequisite" if (not step_records and not plan_bookings)
            else "pass"
        ),
    }


def _audit_plan_samples(plan: Dict[str, Any], contracts: Dict[str, Any]) -> Dict[str, Any]:
    st = plan.get("structured") or {}
    samp = st.get("samples") or st.get("sample_plan") or {}
    supply = contracts.get("sample_supply") or {}
    issues: List[Dict[str, Any]] = []

    if not isinstance(samp, dict) or not samp:
        return {
            "required_total": None,
            "available_total": None,
            "unit": None,
            "formula": None,
            "issues": [{
                "code": "MISSING_SAMPLE_PLAN",
                "severity": "missing_prerequisite",
                "detail": "Structured sample count/volume specification absent in plan; requires verification against raw text.",
            }],
            "status": "missing_prerequisite",
        }

    groups = to_decimal(samp.get("groups") or samp.get("arms") or 1) or Decimal("1")
    conditions = to_decimal(samp.get("conditions") or 1) or Decimal("1")
    replicates = to_decimal(samp.get("replicates") or samp.get("n_per_group") or 1) or Decimal("1")
    timepoints = to_decimal(samp.get("timepoints") or 1) or Decimal("1")
    per_unit = to_decimal(samp.get("per_sample_amount") or samp.get("aliquot") or 1) or Decimal("1")
    attrition = to_decimal(samp.get("attrition_rate") or samp.get("loss_margin") or 0) or Decimal("0")
    if attrition > Decimal("1"):
        attrition = attrition / Decimal("100")

    base_req = groups * conditions * replicates * timepoints * per_unit
    req_with_attrition = base_req * (Decimal("1") + attrition)
    formula = (
        f"{fmt_decimal(groups)} groups * {fmt_decimal(conditions)} cond * "
        f"{fmt_decimal(replicates)} reps * {fmt_decimal(timepoints)} tp * "
        f"{fmt_decimal(per_unit)} * (1 + {fmt_decimal(attrition)}) = {fmt_decimal(req_with_attrition)}"
    )
    req_unit = normalize_unit_token(str(samp.get("unit") or "samples"))

    declared_req = to_decimal(samp.get("declared_total_required") or samp.get("total_samples"))
    if declared_req is not None and declared_req != req_with_attrition and declared_req != base_req:
        issues.append({
            "code": "SAMPLE_ARITHMETIC_MISMATCH",
            "severity": "blocker",
            "detail": f"Declared required samples ({fmt_decimal(declared_req)}) != recomputed ({fmt_decimal(req_with_attrition)}; base {fmt_decimal(base_req)}).",
        })

    avail = to_decimal(
        samp.get("available_supply")
        if samp.get("available_supply") is not None
        else (supply.get("available") if supply.get("available") is not None else supply.get("total_available"))
    )
    avail_unit = normalize_unit_token(str(supply.get("unit") or samp.get("available_unit") or req_unit))

    compared_avail = avail
    if avail is not None and avail_unit.lower() != req_unit.lower():
        conv = convert_unit(avail, avail_unit, req_unit)
        if conv["ok"]:
            compared_avail = conv["value"]
            formula += f" | available converted: {conv['formula']}"
        else:
            issues.append({
                "code": "SAMPLE_UNIT_MISMATCH",
                "severity": "blocker",
                "detail": f"Cannot compare required unit '{req_unit}' against available unit '{avail_unit}': {conv.get('error')}",
            })
            compared_avail = None

    if compared_avail is not None and req_with_attrition > compared_avail:
        issues.append({
            "code": "SAMPLE_SHORTFALL",
            "severity": "blocker",
            "detail": f"Required {fmt_decimal(req_with_attrition)} {req_unit} exceeds available {fmt_decimal(compared_avail)} {req_unit} (deficit {fmt_decimal(req_with_attrition - compared_avail)} {req_unit}).",
        })
    elif avail is None:
        issues.append({
            "code": "MISSING_SAMPLE_SUPPLY_VERIFICATION",
            "severity": "missing_prerequisite",
            "detail": "Available sample stock/source count not verified in contract.",
        })

    return {
        "required_base": fmt_decimal(base_req),
        "required_with_attrition": fmt_decimal(req_with_attrition),
        "declared_required": fmt_decimal(declared_req) if declared_req is not None else None,
        "available_in_req_unit": fmt_decimal(compared_avail) if compared_avail is not None else None,
        "unit": req_unit,
        "formula": formula,
        "issues": issues,
        "status": (
            "fail" if any(i["severity"] == "blocker" for i in issues)
            else "missing_prerequisite" if any(i["severity"] == "missing_prerequisite" for i in issues)
            else "pass"
        ),
    }


def _audit_plan_parameters(plan: Dict[str, Any], contracts: Dict[str, Any]) -> Dict[str, Any]:
    st = plan.get("structured") or {}
    params = st.get("parameters") or st.get("experimental_parameters") or {}
    domains = contracts.get("parameter_domains") or {}
    checks: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []

    param_items: List[Tuple[str, Any]] = []
    if isinstance(params, dict):
        param_items = list(params.items())
    elif isinstance(params, list):
        for item in params:
            if isinstance(item, dict):
                k = str(item.get("name") or item.get("parameter") or item.get("id") or "")
                if k:
                    param_items.append((k, item))

    for pname, pval in param_items:
        p_unit = ""
        raw_val = pval
        if isinstance(pval, dict):
            raw_val = pval.get("value")
            p_unit = normalize_unit_token(str(pval.get("unit") or ""))
        dec_val = to_decimal(raw_val)
        dom = domains.get(pname.lower())
        rec: Dict[str, Any] = {
            "parameter": pname,
            "plan_value": raw_val,
            "plan_unit": p_unit or None,
            "domain_spec": dom,
            "status": "pass",
            "detail": "",
        }
        if not dom:
            rec["status"] = "missing_prerequisite"
            rec["detail"] = "No explicit finite parameter domain found in contracts; verify against scientific source or equipment manual."
            issues.append({"code": "UNSPECIFIED_PARAMETER_DOMAIN", "severity": "missing_prerequisite", "detail": f"{pname}: {rec['detail']}"})
            checks.append(rec)
            continue

        d_unit = normalize_unit_token(str(dom.get("unit") or ""))
        allowed_vals = dom.get("allowed_values") or dom.get("allowed") or dom.get("discrete_values")
        if isinstance(allowed_vals, str) and "|" in allowed_vals:
            allowed_vals = [x.strip() for x in allowed_vals.split("|") if x.strip()]

        if isinstance(allowed_vals, list) and allowed_vals:
            # Check discrete set membership (exact or Decimal-equivalent)
            matched = False
            for av in allowed_vals:
                if str(raw_val).strip().lower() == str(av).strip().lower():
                    matched = True
                    break
                av_dec = to_decimal(av)
                if dec_val is not None and av_dec is not None:
                    cmp_val = dec_val
                    if p_unit and d_unit and p_unit.lower() != d_unit.lower():
                        conv = convert_unit(dec_val, p_unit, d_unit)
                        if conv["ok"]:
                            cmp_val = conv["value"]
                    if cmp_val == av_dec:
                        matched = True
                        break
            if not matched:
                rec["status"] = "fail"
                rec["detail"] = f"Value '{raw_val}' not in allowed discrete domain {allowed_vals}."
                issues.append({"code": "DISCRETE_VALUE_DISALLOWED", "severity": "blocker", "detail": f"{pname}: {rec['detail']}"})
            else:
                rec["detail"] = f"Value '{raw_val}' verified in discrete domain {allowed_vals}."
            checks.append(rec)
            continue

        d_min = to_decimal(dom.get("min") if dom.get("min") is not None else dom.get("min_value"))
        d_max = to_decimal(dom.get("max") if dom.get("max") is not None else dom.get("max_value"))
        if dec_val is None:
            rec["status"] = "missing_prerequisite"
            rec["detail"] = f"Plan value '{raw_val}' is non-numeric; cannot verify against numeric bounds [{d_min}, {d_max}]."
            issues.append({"code": "NON_NUMERIC_PARAM_VALUE", "severity": "missing_prerequisite", "detail": f"{pname}: {rec['detail']}"})
            checks.append(rec)
            continue

        cmp_val = dec_val
        conv_note = ""
        if d_unit and not p_unit:
            rec["status"] = "fail"
            rec["detail"] = f"Missing unit on plan parameter '{pname}' (domain requires '{d_unit}')."
            issues.append({"code": "MISSING_PARAMETER_UNIT", "severity": "blocker", "detail": rec["detail"]})
            checks.append(rec)
            continue
        if p_unit and d_unit and p_unit.lower() != d_unit.lower():
            conv = convert_unit(dec_val, p_unit, d_unit)
            if not conv["ok"]:
                rec["status"] = "fail"
                rec["detail"] = f"Unit mismatch for '{pname}': {conv.get('error')} ({p_unit} vs {d_unit})."
                issues.append({"code": "PARAMETER_UNIT_MISMATCH", "severity": "blocker", "detail": rec["detail"]})
                checks.append(rec)
                continue
            cmp_val = conv["value"]
            conv_note = f" (converted via {conv['formula']})"

        violated = False
        if d_min is not None and cmp_val < d_min:
            violated = True
            rec["detail"] = f"{fmt_decimal(cmp_val)} {d_unit}{conv_note} < allowed min {fmt_decimal(d_min)} {d_unit}."
        if d_max is not None and cmp_val > d_max:
            violated = True
            rec["detail"] = f"{fmt_decimal(cmp_val)} {d_unit}{conv_note} > allowed max {fmt_decimal(d_max)} {d_unit}."
        if violated:
            rec["status"] = "fail"
            issues.append({"code": "PARAMETER_OUT_OF_DOMAIN", "severity": "blocker", "detail": f"{pname}: {rec['detail']}"})
        else:
            rec["detail"] = f"{fmt_decimal(cmp_val)} {d_unit}{conv_note} within [{fmt_decimal(d_min) if d_min is not None else '-inf'}, {fmt_decimal(d_max) if d_max is not None else '+inf'}]."
        checks.append(rec)

    return {
        "checked_count": len(checks),
        "checks": checks,
        "issues": issues,
        "status": (
            "fail" if any(i["severity"] == "blocker" for i in issues)
            else "missing_prerequisite" if (not checks or any(i["severity"] == "missing_prerequisite" for i in issues))
            else "pass"
        ),
    }


def _audit_plan_resources(plan: Dict[str, Any], contracts: Dict[str, Any]) -> Dict[str, Any]:
    st = plan.get("structured") or {}
    reqs = (
        st.get("resources_required")
        or st.get("equipment_required")
        or st.get("equipment")
        or st.get("materials_required")
        or []
    )
    items_checked: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []

    if isinstance(reqs, dict):
        reqs = [{"name": k, **(v if isinstance(v, dict) else {"spec": v})} for k, v in reqs.items()]

    if isinstance(reqs, list):
        for r in reqs:
            rname = str(r.get("name") or r.get("equipment") or r.get("resource") or r.get("item") or "").strip() if isinstance(r, dict) else str(r).strip()
            if not rname:
                continue
            spec = contracts["resources"].get(rname.lower())
            state, reason = _classify_resource_four_state(spec)
            rec = {
                "resource": rname,
                "four_state": state,
                "reason": reason,
                "contract_source": spec.get("_source") if isinstance(spec, dict) else None,
                "lead_time_days": spec.get("lead_time_days") if isinstance(spec, dict) else None,
            }
            items_checked.append(rec)
            if state == "unavailable":
                issues.append({
                    "code": "RESOURCE_UNAVAILABLE",
                    "severity": "blocker",
                    "detail": f"Required resource '{rname}' is unavailable ({reason}).",
                })
            elif state == "unverified_missing_spec":
                issues.append({
                    "code": "RESOURCE_UNVERIFIED",
                    "severity": "missing_prerequisite",
                    "detail": f"Required resource '{rname}' is absent from resource contract; must confirm availability.",
                })
            elif state in ("procurement_needed", "outsourceable"):
                issues.append({
                    "code": f"RESOURCE_{state.upper()}",
                    "severity": "conditional",
                    "detail": f"Required resource '{rname}' requires {state} (lead_time_days={rec['lead_time_days']}).",
                })

    return {
        "checked_count": len(items_checked),
        "resources": items_checked,
        "issues": issues,
        "status": (
            "fail" if any(i["severity"] == "blocker" for i in issues)
            else "missing_prerequisite" if (not items_checked or any(i["severity"] == "missing_prerequisite" for i in issues))
            else "conditional" if any(i["severity"] == "conditional" for i in issues)
            else "pass"
        ),
    }


def _scan_compliance_triggers(text: str, structured: Dict[str, Any]) -> Dict[str, Any]:
    rules = load_rules_json()
    low = text.lower()
    triggered: List[Dict[str, Any]] = []
    approval_text = json.dumps(structured.get("ethics") or structured.get("safety") or structured.get("approvals") or {}, ensure_ascii=False).lower()

    for trig in rules.get("compliance_triggers", []):
        hits = [kw for kw in trig.get("keywords", []) if kw.lower() in low]
        if not hits:
            continue
        approved = bool(
            re.search(r"(?:approved|approval[_\s]*id|protocol\s*#\s*[a-z0-9-]+|已获批|审批通过)", approval_text, re.IGNORECASE)
        )
        triggered.append({
            "trigger_id": trig["trigger_id"],
            "category": trig["category"],
            "matched_keywords": hits[:6],
            "approval_body": trig["approval_body"],
            "required_materials": trig["required_materials"],
            "typical_lead_time_days": trig["typical_lead_time_days"],
            "mandatory_pre_start_gate": trig["mandatory_pre_start_gate"],
            "approval_confirmed_in_structured_input": approved,
            "status": "pass" if approved else "conditional" if approval_text != "{}" else "missing_prerequisite",
        })

    return {
        "triggered_count": len(triggered),
        "triggers": triggered,
        "status": (
            "missing_prerequisite" if any(t["status"] == "missing_prerequisite" for t in triggered)
            else "conditional" if any(t["status"] == "conditional" for t in triggered)
            else "pass" if triggered
            else "missing_prerequisite"
        ),
    }


def _build_initial_domain_checks(
    plan: Dict[str, Any],
    budget_res: Dict[str, Any],
    sched_res: Dict[str, Any],
    samp_res: Dict[str, Any],
    param_res: Dict[str, Any],
    res_res: Dict[str, Any],
    comp_res: Dict[str, Any],
) -> List[Dict[str, Any]]:
    st = plan.get("structured") or {}
    text_low = (plan.get("raw_text") or "").lower()
    src = plan["source_file"]

    def make_check(
        domain: str,
        domain_zh: str,
        status: str,
        summary: str,
        provenance_type: str,
        evidence_quote: str,
        missing_items: List[str],
        action: str,
    ) -> Dict[str, Any]:
        return {
            "domain": domain,
            "domain_zh": domain_zh,
            "status": status,
            "summary": summary,
            "provenance_type": provenance_type,
            "evidence": (
                [{"source_file": src, "locator": "plan_document", "verbatim_quote": evidence_quote}]
                if evidence_quote else []
            ),
            "missing_items": missing_items,
            "recommended_action": action,
        }

    has_hyp = bool(st.get("hypothesis") or st.get("hypotheses") or re.search(r"(?:hypothes|variable|endpoint|假设|变量|指标)", text_low))
    has_ctrl = bool(st.get("controls") or re.search(r"(?:control|sham|vehicle|placebo|blank|baseline|对照|阴性|阳性|基线)", text_low))
    has_risk = bool(st.get("risks") or st.get("contingencies") or re.search(r"(?:risk|fallback|contingenc|abort|mitigat|风险|异常|降级|替代)", text_low))

    # Combine timeline/cost/samples status
    tcs_statuses = [budget_res["status"], sched_res["status"], samp_res["status"]]
    tcs_status = (
        "fail" if "fail" in tcs_statuses
        else "missing_prerequisite" if "missing_prerequisite" in tcs_statuses
        else "conditional" if "conditional" in tcs_statuses
        else "pass"
    )
    tcs_missing = []
    if budget_res["status"] == "missing_prerequisite":
        tcs_missing.append("Line-item cost / unit prices or budget ceiling")
    if sched_res["status"] == "missing_prerequisite":
        tcs_missing.append("Step-by-step duration breakdown or booking slots")
    if samp_res["status"] == "missing_prerequisite":
        tcs_missing.append("Sample quantity conservation or supply verification")

    # Extract concise verbatim quote from raw_text if present
    first_nonempty = next((ln.strip()[:140] for ln in (plan.get("raw_text") or "").splitlines() if ln.strip()), "")

    return [
        make_check(
            "hypotheses_and_variables", "假设与变量",
            "conditional" if has_hyp else "missing_prerequisite",
            "Hypothesis/variable keywords detected; requires Stage 2 semantic verification of testability and readout thresholds." if has_hyp else "Hypothesis, variables, or readout criteria not explicitly detected in plan.",
            "plan_document",
            first_nonempty if has_hyp else "",
            [] if has_hyp else ["Explicit testable hypothesis, independent/dependent/confounding variables, and quantitative readout threshold"],
            "Verify variable definitions, units, and quantitative success criteria against actual scientific source in Stage 2.",
        ),
        make_check(
            "controls", "对照组",
            "conditional" if has_ctrl else "missing_prerequisite",
            "Control keywords detected; confirm positive/negative/vehicle controls, randomization, and inclusion in budget/sample counts." if has_ctrl else "No explicit control arms or replicate structure detected (absent != satisfied).",
            "plan_document",
            first_nonempty if has_ctrl else "",
            [] if has_ctrl else ["Explicit positive/negative/baseline controls, replicate counts, and control-arm resource accounting"],
            "Confirm control arms and whether they are counted in sample and reagent totals.",
        ),
        make_check(
            "equipment_and_materials", "设备与材料",
            res_res["status"],
            f"Checked {res_res['checked_count']} resource entries via 4-state availability matcher; {len(res_res['issues'])} issue(s).",
            "prospective_planning_contract",
            first_nonempty if res_res["checked_count"] > 0 else "",
            [i["detail"] for i in res_res["issues"] if i["severity"] == "missing_prerequisite"],
            "Resolve unavailable or unverified equipment/reagents via outsourcing, procurement, or redesign.",
        ),
        make_check(
            "timeline_cost_and_samples", "时间成本与样本",
            tcs_status,
            f"Budget={budget_res['status']} (recomputed={budget_res['recomputed_total']}, cap={budget_res['budget_cap']}); Schedule={sched_res['status']} (critical_path_days={sched_res['effective_critical_path_days']}, conflicts={len(sched_res['booking_conflicts'])}); Samples={samp_res['status']}.",
            "computed_arithmetic",
            first_nonempty if tcs_status != "missing_prerequisite" else "",
            tcs_missing,
            "Reconcile any budget overrun, booking overlap, lead-time violation, or sample shortfall before execution.",
        ),
        make_check(
            "parameter_domains", "参数范围",
            param_res["status"],
            f"Audited {param_res['checked_count']} parameters against finite domains; {len(param_res['issues'])} issue(s).",
            "prospective_planning_contract",
            first_nonempty if param_res["checked_count"] > 0 else "",
            [i["detail"] for i in param_res["issues"] if i["severity"] == "missing_prerequisite"],
            "Constrain out-of-domain parameters and verify units/tolerances against equipment manuals and literature.",
        ),
        make_check(
            "risks_and_contingencies", "风险与异常",
            "conditional" if has_risk else "missing_prerequisite",
            "Risk/contingency terms detected; verify concrete fallback paths, abort thresholds, and human-escalation nodes." if has_risk else "No explicit failure-mode, fallback, or abort-threshold protocol found.",
            "plan_document",
            first_nonempty if has_risk else "",
            [] if has_risk else ["Equipment failure fallback, lot-variation check, sample-shortfall stopping rule, and escalation triggers"],
            "Add concrete fallback paths and human-review escalation rules for every high-severity risk.",
        ),
        make_check(
            "ethics_and_safety", "伦理与安全",
            comp_res["status"],
            f"Detected {comp_res['triggered_count']} compliance trigger(s): {[t['trigger_id'] for t in comp_res['triggers']]}.",
            "sop_or_policy",
            first_nonempty if comp_res["triggered_count"] > 0 else "",
            [f"{t['trigger_id']}: missing verified approval ({t['approval_body']})" for t in comp_res["triggers"] if t["status"] != "pass"] or ["Explicit declaration of whether animal/human/BSL/hazardous/personal-data compliance applies"],
            "Obtain mandatory pre-start institutional approvals (IRB/IACUC/IBC/EHS) and align review lead time with start date.",
        ),
    ]


def _compute_verdict(
    domain_checks: List[Dict[str, Any]],
    all_issues: List[Dict[str, Any]],
    unreadable_docs: List[Dict[str, Any]],
) -> Tuple[str, str]:
    has_blocker = any(i.get("severity") == "blocker" for i in all_issues) or any(c["status"] in ("fail", "conflict") for c in domain_checks)
    has_missing = any(c["status"] == "missing_prerequisite" for c in domain_checks) or bool(unreadable_docs)
    has_conditional = any(c["status"] == "conditional" for c in domain_checks) or any(i.get("severity") == "conditional" for i in all_issues)

    if has_blocker:
        return "infeasible", "redesign_required"
    if unreadable_docs and sum(1 for c in domain_checks if c["status"] == "missing_prerequisite") >= 4:
        return "insufficient_information", "escalate_human_review"
    if has_missing or has_conditional:
        return "conditionally_feasible", "proceed_after_conditions"
    return "feasible", "proceed_now"


def _build_version_comparison(plan_audits: List[Dict[str, Any]], raw_plans: List[Dict[str, Any]]) -> Dict[str, Any]:
    raw_by_id = {p["plan_id"]: p for p in raw_plans}
    transitions: List[Dict[str, Any]] = []
    for i in range(len(plan_audits) - 1):
        p_old = plan_audits[i]
        p_new = plan_audits[i + 1]
        old_codes = {b["code"] for b in p_old["blockers"]}
        new_codes = {b["code"] for b in p_new["blockers"]}
        diff_txt = compute_text_diff_summary(
            raw_by_id[p_old["plan_id"]]["raw_text"],
            raw_by_id[p_new["plan_id"]]["raw_text"],
        )
        transitions.append({
            "from_plan_id": p_old["plan_id"],
            "to_plan_id": p_new["plan_id"],
            "verdict_change": f"{p_old['verdict']} -> {p_new['verdict']}",
            "resolved_blockers": sorted(old_codes - new_codes),
            "introduced_blockers": sorted(new_codes - old_codes),
            "persisting_blockers": sorted(old_codes & new_codes),
            "cost_old": p_old["arithmetic"]["budget"]["recomputed_total"],
            "cost_new": p_new["arithmetic"]["budget"]["recomputed_total"],
            "critical_path_days_old": p_old["arithmetic"]["schedule"]["effective_critical_path_days"],
            "critical_path_days_new": p_new["arithmetic"]["schedule"]["effective_critical_path_days"],
            "text_diff": diff_txt,
        })

    rank_score = {
        "feasible": 0,
        "conditionally_feasible": 1,
        "insufficient_information": 2,
        "infeasible": 3,
    }
    ranked = sorted(
        plan_audits,
        key=lambda pa: (
            rank_score.get(pa["verdict"], 9),
            len(pa["blockers"]),
            len(pa["missing_information"]),
            pa["plan_id"],
        ),
    )
    recommended = ranked[0]["plan_id"] if ranked else None
    return {
        "plans_count": len(plan_audits),
        "ranking": [
            {
                "rank": idx,
                "plan_id": pa["plan_id"],
                "plan_version": pa["plan_version"],
                "verdict": pa["verdict"],
                "action_bucket": pa["action_bucket"],
                "blocker_count": len(pa["blockers"]),
                "condition_count": len(pa["conditions_for_proceeding"]),
                "missing_count": len(pa["missing_information"]),
            }
            for idx, pa in enumerate(ranked, 1)
        ],
        "recommended_plan_id": recommended,
        "transitions": transitions,
    }


def _render_dossier_md(
    contract: Dict[str, Any],
    docs: List[Dict[str, Any]],
    contracts_data: Dict[str, Any],
    plan_audits: List[Dict[str, Any]],
    version_cmp: Dict[str, Any],
    exceptions: List[Dict[str, Any]],
) -> str:
    lines: List[str] = [
        f"# Stage 2 Semantic Audit Dossier — `{contract['case_id']}`",
        "",
        f"- **Generated (UTC)**: `{utc_now_iso()}`",
        f"- **Output Contract Fields Detected**: `{contract['output_contract_fields']}`",
        f"- **Required Output Files Detected**: `{contract['required_output_files']}`",
        f"- **Candidate Plans Detected**: `{len(plan_audits)}` (`{[p['plan_id'] for p in plan_audits]}`)",
        f"- **Contract Sources**: `{contracts_data['contract_sources']}`",
        f"- **Budget Cap**: `{contracts_data['budget_cap']}` ({contracts_data['budget_currency']}) | **Deadline (days)**: `{contracts_data['deadline_days']}`",
        "",
        "## 1. Input Inventory & File Integrity",
    ]
    for d in docs:
        lines.append(
            f"- `{d['rel_path']}` | role=`{d['role']}` | parse=`{d['parse_status']}` | sha256=`{(d['sha256'] or '')[:12]}` | err=`{d['error_code']}`"
        )
    if exceptions:
        lines.append("\n### Input Exceptions / Unreadable Materials")
        for ex in exceptions:
            lines.append(f"- **{ex.get('error_code')}** (`{ex.get('path')}`): {ex.get('detail')}")

    lines.append("\n## 2. Deterministic Per-Plan Audit Summary")
    for pa in plan_audits:
        lines.extend([
            f"\n### Plan `{pa['plan_id']}` ({pa['plan_version']}) — Provisional Verdict: `{pa['verdict']}` (`{pa['action_bucket']}`)",
            f"- Source: `{pa['source_file']}`",
            f"- Budget: status=`{pa['arithmetic']['budget']['status']}`, recomputed=`{pa['arithmetic']['budget']['recomputed_total']}`, declared=`{pa['arithmetic']['budget']['declared_total']}`, cap=`{pa['arithmetic']['budget']['budget_cap']}`, surplus/deficit=`{pa['arithmetic']['budget']['surplus_or_deficit']}`",
            f"- Schedule: status=`{pa['arithmetic']['schedule']['status']}`, critical_path_days=`{pa['arithmetic']['schedule']['effective_critical_path_days']}`, booking_conflicts=`{len(pa['arithmetic']['schedule']['booking_conflicts'])}`",
            f"- Samples: status=`{pa['arithmetic']['samples']['status']}`, required=`{pa['arithmetic']['samples']['required_with_attrition']}`, available=`{pa['arithmetic']['samples']['available_in_req_unit']}`, formula=`{pa['arithmetic']['samples']['formula']}`",
            f"- Parameters: status=`{pa['arithmetic']['parameters']['status']}`, checked=`{pa['arithmetic']['parameters']['checked_count']}`",
            f"- Resources: status=`{pa['arithmetic']['resources']['status']}`, checked=`{pa['arithmetic']['resources']['checked_count']}`",
            f"- Compliance Triggers: `{[t['trigger_id'] for t in pa['arithmetic']['compliance']['triggers']]}`",
        ])
        if pa["blockers"]:
            lines.append("- **Hard Blockers**:")
            for b in pa["blockers"]:
                lines.append(f"  - `[{b['code']}]` {b['detail']}")
        if pa["missing_information"]:
            lines.append("- **Missing Prerequisites (Absent != Satisfied)**:")
            for m in pa["missing_information"][:12]:
                lines.append(f"  - {m}")

    lines.append("\n## 3. Cross-Version Comparison")
    lines.append(f"- Provisional Recommended Plan: `{version_cmp.get('recommended_plan_id')}`")
    for tr in version_cmp.get("transitions", []):
        lines.append(
            f"- `{tr['from_plan_id']} -> {tr['to_plan_id']}`: verdict `{tr['verdict_change']}`, resolved=`{tr['resolved_blockers']}`, introduced=`{tr['introduced_blockers']}`, persisting=`{tr['persisting_blockers']}`"
        )

    lines.extend([
        "",
        "## 4. Stage 2 Semantic Review Instructions & `/app/work/audit_findings.json` Schema",
        "Inspect `/input/case.json`, `/input/task.md`, and all actual source/plan files to verify natural-language constraints, literature grounding, controls, SOPs, and any prose-only costs/schedules/parameters not structured in JSON.",
        "Use `python3 \"$SKILL_DIR/scripts/calc_helper.py\"` for ANY arithmetic or unit conversion—never do mental math.",
        "Write grounded overrides and custom `output_contract` fields into `/app/work/audit_findings.json` using this schema:",
        "```json",
        json.dumps({
            "case_status_override": None,
            "overall_verdict_override": None,
            "recommended_plan_id_override": None,
            "executive_summary": "Concise grounded decision summary.",
            "plan_updates": {
                "<plan_id>": {
                    "verdict": "conditionally_feasible",
                    "action_bucket": "proceed_after_conditions",
                    "domain_checks": [
                        {
                            "domain": "hypotheses_and_variables",
                            "status": "pass",
                            "summary": "Grounded finding...",
                            "provenance_type": "scientific_source",
                            "evidence": [
                                {"source_file": "relative/path", "locator": "page:2|line:14", "verbatim_quote": "exact quote from source"}
                            ],
                            "missing_items": [],
                            "recommended_action": "Concrete action"
                        }
                    ],
                    "extra_blockers": [],
                    "conditions_for_proceeding": [
                        {"condition": "Obtain IRB approval", "owner": "PI", "verification_method": "Attach signed IRB ID"}
                    ],
                    "extra_missing_information": []
                }
            },
            "confirmation_items": [
                {"category": "ethics|safety|equipment|expert", "item": "...", "status": "unconfirmed", "required_action": "..."}
            ],
            "custom_output_contract_fields": {},
            "uncertainty": [
                {"item": "...", "reason": "...", "impact": "..."}
            ],
            "change_records": [
                {"stage": "stage2_semantic_audit", "description": "..."}
            ]
        }, ensure_ascii=False, indent=2),
        "```",
    ])
    return "\n".join(lines) + "\n"


def run_engine(input_dir: pathlib.Path, work_dir: pathlib.Path, output_dir: pathlib.Path) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "audit_log.jsonl"
    if log_path.exists():
        log_path.unlink()

    tools = detect_available_tools()
    append_jsonl(log_path, {"ts": utc_now_iso(), "event": "engine_start", "input_dir": str(input_dir), "tools": tools})

    contract = parse_case_and_contract(input_dir)
    all_files, dir_exceptions = _walk_input_files(input_dir)
    docs: List[Dict[str, Any]] = []
    file_exceptions: List[Dict[str, Any]] = list(dir_exceptions)

    for fpath in all_files:
        rel = fpath.relative_to(input_dir).as_posix()
        doc = extract_document(fpath, rel)
        doc["role"] = _classify_doc_role(rel, doc)
        docs.append(doc)
        if doc["error_code"]:
            file_exceptions.append({
                "error_code": doc["error_code"],
                "path": rel,
                "detail": doc["error_detail"] or doc["parse_status"],
                "recovery_action": "Inspect source file manually, supply readable UTF-8/text-layer version, or request missing pages.",
            })

    unreadable_docs = [d for d in docs if d["parse_status"] in ("unreadable", "error", "scanned_or_no_text")]
    contracts_data = _discover_contracts(contract["case_json"], docs)
    raw_plans = _discover_candidate_plans(contract["case_json"], docs)

    plan_audits: List[Dict[str, Any]] = []
    for plan in raw_plans:
        b_res = _audit_plan_budget(plan, contracts_data)
        s_res = _audit_plan_schedule_and_bookings(plan, contracts_data)
        smp_res = _audit_plan_samples(plan, contracts_data)
        p_res = _audit_plan_parameters(plan, contracts_data)
        r_res = _audit_plan_resources(plan, contracts_data)
        c_res = _scan_compliance_triggers(plan["raw_text"], plan.get("structured") or {})

        domain_checks = _build_initial_domain_checks(plan, b_res, s_res, smp_res, p_res, r_res, c_res)
        all_issues = b_res["issues"] + s_res["issues"] + smp_res["issues"] + p_res["issues"] + r_res["issues"]
        blockers = [i for i in all_issues if i.get("severity") == "blocker"]
        conditions: List[Dict[str, Any]] = [
            {
                "condition": i["detail"],
                "owner": "Lab / PI",
                "verification_method": "Confirm updated contract/booking/procurement receipt before start.",
                "source_code": i["code"],
            }
            for i in all_issues if i.get("severity") == "conditional"
        ]
        for trig in c_res["triggers"]:
            if trig["status"] != "pass":
                conditions.append({
                    "condition": f"Obtain {trig['approval_body']} clearance for {trig['category']} (typical lead time {trig['typical_lead_time_days']} days).",
                    "owner": "PI / Compliance Officer",
                    "verification_method": f"Submit required materials: {', '.join(trig['required_materials'])}.",
                    "source_code": trig["trigger_id"],
                })

        missing_info: List[str] = []
        for dc in domain_checks:
            for mi in dc.get("missing_items", []):
                if mi not in missing_info:
                    missing_info.append(mi)

        verdict, bucket = _compute_verdict(domain_checks, all_issues, unreadable_docs)
        plan_audits.append({
            "plan_id": plan["plan_id"],
            "plan_version": plan["plan_version"],
            "title": plan["title"],
            "source_file": plan["source_file"],
            "verdict": verdict,
            "action_bucket": bucket,
            "domain_checks": domain_checks,
            "blockers": blockers,
            "conditions_for_proceeding": conditions,
            "missing_information": missing_info,
            "arithmetic": {
                "budget": b_res,
                "schedule": s_res,
                "samples": smp_res,
                "parameters": p_res,
                "resources": r_res,
                "compliance": c_res,
            },
        })

    version_cmp = _build_version_comparison(plan_audits, raw_plans)
    rec_id = version_cmp.get("recommended_plan_id")
    rec_plan = next((p for p in plan_audits if p["plan_id"] == rec_id), plan_audits[0] if plan_audits else None)
    overall_verdict = rec_plan["verdict"] if rec_plan else "insufficient_information"
    early_status = "partial"  # Always partial until Stage 2/3 semantic verification completes

    sources_list = [
        {
            "source_file": d["rel_path"],
            "role": d["role"],
            "sha256": d["sha256"],
            "parse_status": d["parse_status"],
            "provenance_type": (
                "prospective_planning_contract" if d["role"] == "resource_price_booking_contract"
                else "scientific_source" if d["role"] == "scientific_source"
                else "sop_or_policy" if d["role"] == "sop_or_ethics_policy"
                else "plan_document"
            ),
        }
        for d in docs
    ]

    confirmation_and_escalation = {
        "prospective_boundary_notice": PROSPECTIVE_BOUNDARY_NOTICE,
        "expert_and_compliance_confirmations": [
            {
                "plan_id": pa["plan_id"],
                "conditions": pa["conditions_for_proceeding"],
                "missing_information": pa["missing_information"],
            }
            for pa in plan_audits
        ],
        "input_exceptions": file_exceptions,
    }

    early_result: Dict[str, Any] = {
        "case_id": contract["case_id"],
        "status": early_status,
        "overall_verdict": overall_verdict,
        "recommended_plan_id": rec_id,
        "prospective_boundary_notice": PROSPECTIVE_BOUNDARY_NOTICE,
        "summary": {
            "stage": "stage1_deterministic_checkpoint",
            "plans_audited": len(plan_audits),
            "input_files_discovered": len(docs),
            "unreadable_or_corrupt_files": len(unreadable_docs),
            "note": "Early honest checkpoint written by Stage 1 deterministic engine; awaiting Stage 2 semantic review and Stage 3 8-gate verification.",
        },
        "plan_audits": plan_audits,
        "version_comparison": version_cmp,
        "resource_budget_schedule": {
            "budget_cap": fmt_decimal(contracts_data["budget_cap"]) if contracts_data["budget_cap"] is not None else None,
            "budget_currency": contracts_data["budget_currency"],
            "deadline_days": fmt_decimal(contracts_data["deadline_days"]) if contracts_data["deadline_days"] is not None else None,
            "per_plan": {pa["plan_id"]: pa["arithmetic"] for pa in plan_audits},
        },
        "confirmation_and_escalation": confirmation_and_escalation,
        "sources": sources_list,
        "uncertainty": [
            {
                "item": "stage2_pending",
                "reason": "Prose-only scientific claims, controls, and non-JSON constraints require Stage 2 semantic verification.",
                "impact": "Provisional verdicts may tighten once Stage 2 completes.",
            }
        ] + [
            {"item": ex.get("path"), "reason": f"{ex.get('error_code')}: {ex.get('detail')}", "impact": "Source could not be fully parsed."}
            for ex in file_exceptions
        ],
        "change_records": [
            {
                "ts": utc_now_iso(),
                "stage": "stage1_deterministic_engine",
                "description": f"Inventoried {len(docs)} files, audited {len(plan_audits)} candidate plan(s), wrote early honest result.json.",
            }
        ],
        "verification": {"overall_pass": False, "note": "Pending Stage 3 finalize_and_verify.py"},
    }

    # Populate any extra required output_contract fields honestly as placeholders until Stage 2/3
    custom_scaffold: Dict[str, Any] = {}
    for f in contract["output_contract_fields"]:
        if f not in early_result:
            early_result[f] = None
            custom_scaffold[f] = f"TODO: populate {f} grounded in actual sources"

    # Write pre-filled Stage 2 override template for zero-friction Harness convergence
    findings_template = {
        "case_status_override": "partial" if unreadable_docs else "completed",
        "overall_verdict_override": overall_verdict,
        "recommended_plan_id_override": rec_id,
        "executive_summary": "TODO: concise grounded decision across all candidate plan versions.",
        "plan_updates": {
            pa["plan_id"]: {
                "verdict": pa["verdict"],
                "action_bucket": pa["action_bucket"],
                "replace_blockers": False,
                "domain_checks": pa["domain_checks"],
                "conditions_for_proceeding": pa["conditions_for_proceeding"],
            }
            for pa in plan_audits
        },
        "custom_output_contract_fields": custom_scaffold,
        "uncertainty": [
            {"item": ex.get("path"), "reason": f"{ex.get('error_code')}: {ex.get('detail')}", "impact": "Unreadable input"}
            for ex in file_exceptions
        ],
        "change_records": [{"stage": "stage2_semantic_audit", "description": "Verified all 7 domains against actual sources and contracts."}],
    }

    engine_state = {
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "tools": tools,
        "contract": {k: v for k, v in contract.items() if k != "task_md_text"},
        "docs": [{k: v for k, v in d.items() if k not in ("text", "segments")} for d in docs],
        "contracts_data": {
            **contracts_data,
            "budget_cap": fmt_decimal(contracts_data["budget_cap"]) if contracts_data["budget_cap"] is not None else None,
            "deadline_days": fmt_decimal(contracts_data["deadline_days"]) if contracts_data["deadline_days"] is not None else None,
        },
        "file_exceptions": file_exceptions,
        "early_result": early_result,
    }

    write_json(work_dir / "engine_state.json", engine_state)
    write_json(work_dir / "audit_findings_template.json", findings_template)
    write_json(output_dir / "result.json", early_result)
    dossier_md = _render_dossier_md(contract, docs, contracts_data, plan_audits, version_cmp, file_exceptions)
    (work_dir / "audit_dossier.md").write_text(dossier_md, encoding="utf-8")

    append_jsonl(log_path, {
        "ts": utc_now_iso(),
        "event": "stage1_complete",
        "case_id": contract["case_id"],
        "plans_count": len(plan_audits),
        "recommended_plan_id": rec_id,
        "exceptions_count": len(file_exceptions),
    })
    return engine_state


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage 1 deterministic experimental feasibility audit engine.")
    ap.add_argument("--input", required=True, help="Path to /input directory (read-only)")
    ap.add_argument("--work", required=True, help="Path to /app/work directory")
    ap.add_argument("--output", required=True, help="Path to /app/output directory")
    args = ap.parse_args()

    state = run_engine(pathlib.Path(args.input), pathlib.Path(args.work), pathlib.Path(args.output))
    print(json.dumps({
        "status": "stage1_ok",
        "case_id": state["contract"]["case_id"],
        "plans_audited": len(state["early_result"]["plan_audits"]),
        "recommended_plan_id": state["early_result"]["recommended_plan_id"],
        "exceptions": len(state["file_exceptions"]),
        "dossier": str(pathlib.Path(args.work) / "audit_dossier.md"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
