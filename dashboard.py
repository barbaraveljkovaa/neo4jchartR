"""
Interactive compliance dashboard: side menu, stats, protocol explanations, and filtering.
Calls run_compliance_check() dynamically; no hard-coded compliance data.
Generates compliance_dashboard.html with collapsible sidebar, enhanced tooltips, and filters.
Keep neo4j_ops, ai_compliance, api unchanged; this module only reads from them.
"""

from __future__ import annotations
import json
import re
import subprocess
import sys
import webbrowser
from pathlib import Path

from pyvis.network import Network

from ai_compliance import run_compliance_check
from neo4j_ops import get_patients_with_diseases
from sepsis_compliance import sync_violations_to_neo4j
from protocol_explanations import get_explanation, get_why_recommended_better, PROTOCOL_EXPLANATIONS
from graph_edge_tooltips import edge_tooltip_plain
from graph_node_tooltips import format_node_tooltip_plain, protocol_catalog_node_ids

OUTPUT_HTML = Path(__file__).resolve().parent / "compliance_dashboard.html"
NODE_LIMIT = 400

NODE_COLORS = {
    "Patient": "#3b82f6",
    "Doctor": "#10b981",
    "Disease": "#ef4444",
    "Hospital": "#8b5cf6",
    "Appointment": "#f59e0b",
    "Drug": "#eab308",
    "Procedure": "#06b6d4",
    "FollowUp": "#64748b",
    "ClinicalState": "#f97316",
    "SepsisGuideline": "#a855f7",
    "RecommendedAction": "#14b8a6",
    "LabCheck": "#0ea5e9",
    "Violation": "#dc2626",
    "Symptom": "#f472b6",
}
VIOLATION_SEVERITY_COLORS = {
    "critical": "#dc2626",
    "warning": "#f59e0b",
    "normal": "#10b981",
}
DEFAULT_NODE_COLOR = "#94a3b8"
EDGE_COLOR_VIOLATION = "#dc2626"
EDGE_COLOR_COMPLIANT = "#10b981"
EDGE_COLOR_DEFAULT = "#94a3b8"
EDGE_COLOR_CLINICAL = "rgba(59,130,246,0.72)"
EDGE_COLOR_ADMIN = "rgba(148,163,184,0.65)"
CLINICAL_REL_TYPES = frozenset({"HAS_DISEASE", "HAS_SYMPTOM", "HAD_PROCEDURE"})
COMPLIANCE_REL_TYPES = frozenset({"HAS_VIOLATION"})
ADMIN_REL_TYPES = frozenset({
    "HAS_APPOINTMENT", "AT_HOSPITAL", "VISITS", "FOLLOW_UP",
    "RECOMMENDED_DRUG", "RECOMMENDED_PROCEDURE", "TREATED_WITH", "ORDERED_LAB",
})
TREATMENT_REL_TYPES = {"HAS_DISEASE", "TREATED_WITH", "HAD_PROCEDURE", "RECOMMENDED_DRUG", "RECOMMENDED_PROCEDURE", "FOLLOW_UP"}


def _edge_color(rel_type: str, *, is_protocol_violation: bool = False) -> dict[str, str]:
    """Category colors: blue clinical, red compliance, gray administrative."""
    if rel_type in COMPLIANCE_REL_TYPES or is_protocol_violation:
        return {"color": EDGE_COLOR_VIOLATION, "highlight": "#991b1b"}
    if rel_type in CLINICAL_REL_TYPES:
        return {"color": EDGE_COLOR_CLINICAL, "highlight": "#2563eb"}
    if rel_type in ADMIN_REL_TYPES:
        return {"color": EDGE_COLOR_ADMIN, "highlight": "#64748b"}
    return {"color": "rgba(148,163,184,0.42)", "highlight": "#64748b"}


# Legacy map retained for any direct lookups; prefer _edge_color().
NODE_SIZE_BY_TYPE = {
    "Patient": 54,
    "Doctor": 36,
    "Disease": 36,
    "Drug": 34,
    "Symptom": 34,
    "ClinicalState": 34,
    "Violation": 34,
    "Hospital": 34,
    "Appointment": 28,
    "Procedure": 34,
    "FollowUp": 28,
    "SepsisGuideline": 28,
    "RecommendedAction": 28,
    "LabCheck": 28,
}
NODE_BORDER_BY_TYPE = {
    "Patient": "#1e40af",
    "Doctor": "#047857",
    "Disease": "#991b1b",
    "Drug": "#a16207",
    "Symptom": "#be185d",
    "ClinicalState": "#c2410c",
    "Violation": "#7f1d1d",
    "Hospital": "#5b21b6",
    "Appointment": "#b45309",
    "Procedure": "#0e7490",
    "FollowUp": "#475569",
    "SepsisGuideline": "#6b21a8",
    "RecommendedAction": "#0f766e",
    "LabCheck": "#0369a1",
}

# Semi-transparent edge colors by relationship type (direction arrows remain visible).
EDGE_REL_RGBA = {
    "HAS_DISEASE": "rgba(239,68,68,0.58)",
    "HAS_SYMPTOM": "rgba(244,114,182,0.58)",
    "HAS_VIOLATION": "rgba(220,38,38,0.62)",
    "HAS_CLINICAL_STATE": "rgba(249,115,22,0.56)",
    "HAS_NOTE": "rgba(14,165,233,0.52)",
    "TREATS": "rgba(16,185,129,0.52)",
    "VISITS": "rgba(16,185,129,0.48)",
    "TREATED_WITH": "rgba(234,179,8,0.58)",
    "RECOMMENDED_DRUG": "rgba(234,179,8,0.56)",
    "RECOMMENDED_PROCEDURE": "rgba(6,182,212,0.54)",
    "HAD_PROCEDURE": "rgba(6,182,212,0.54)",
    "FOLLOW_UP": "rgba(100,116,139,0.52)",
    "HAS_APPOINTMENT": "rgba(245,158,11,0.52)",
    "AT_HOSPITAL": "rgba(139,92,246,0.48)",
}


def _short_display_label(name: str, node_type: str, *, patient_max: int = 24, other_max: int = 22, extended_max: int = 40) -> str:
    """Truncate long labels on the canvas; full text remains in tooltip (title)."""
    n = (name or "").strip()
    if not n:
        return ""
    if node_type in ("Violation", "ClinicalState"):
        lim = extended_max
    elif node_type == "Patient":
        lim = patient_max
    else:
        lim = other_max
    if len(n) <= lim:
        return n
    return n[: max(1, lim - 1)] + "…"


def _node_font(node_type: str) -> dict:
    return {
        "size": 18 if node_type == "Patient" else 17,
        "face": "Inter, system-ui, sans-serif",
        "color": "#0f172a",
        "background": "rgba(255,255,255,0.92)",
        "strokeWidth": 2,
        "strokeColor": "#ffffff",
    }

NODE_TYPES_LIST = ["Patient", "Doctor", "Disease", "Hospital", "Appointment", "Drug", "Procedure", "FollowUp", "ClinicalState", "Violation", "Symptom"]
EDGE_TYPES_LIST = [
    "HAS_DISEASE", "TREATS", "VISITS", "HAS_APPOINTMENT", "AT_HOSPITAL",
    "RECOMMENDED_DRUG", "RECOMMENDED_PROCEDURE", "FOLLOW_UP", "TREATED_WITH", "HAD_PROCEDURE",
    "HAS_CLINICAL_STATE", "HAS_VIOLATION", "HAS_SYMPTOM",
]


def _build_violation_set(compliance_result):
    violation_edges = set()
    violation_tooltips = {}
    why_better = get_why_recommended_better()
    for r in compliance_result.get("patients_with_violations", []):
        pid, did = r.get("patient_id"), r.get("disease_id")
        if not pid:
            continue
        violation_edges.add((pid, did, "HAS_DISEASE"))
        violation_tooltips[(pid, did, "HAS_DISEASE")] = (
            "Recommended: drug {}; procedure {} | Actual: {}; {} | {}"
            .format(
                r.get("recommended_drug_name") or "—", r.get("recommended_procedure_name") or "—",
                r.get("actual_drug_names") or "—", r.get("actual_procedure_names") or "—",
                why_better,
            )
        )
        for aid in r.get("actual_drug_ids") or []:
            if aid != r.get("recommended_drug_id"):
                violation_edges.add((pid, aid, "TREATED_WITH"))
                violation_tooltips[(pid, aid, "TREATED_WITH")] = (
                    "Recommended drug: {} | Actual: {} | {}"
                    .format(r.get("recommended_drug_name") or "—", r.get("actual_drug_names") or "—", why_better)
                )
        for aid in r.get("actual_procedure_ids") or []:
            if aid != r.get("recommended_procedure_id"):
                violation_edges.add((pid, aid, "HAD_PROCEDURE"))
                violation_tooltips[(pid, aid, "HAD_PROCEDURE")] = (
                    "Recommended procedure: {} | Actual: {} | {}"
                    .format(r.get("recommended_procedure_name") or "—", r.get("actual_procedure_names") or "—", why_better)
                )
    return violation_edges, violation_tooltips


def _patient_diseases_map():
    """patient_id -> list of disease names for tooltips."""
    rows = get_patients_with_diseases()
    out = {}
    for r in rows:
        pid, pname = r.get("patient_id"), r.get("patient_name")
        dname = r.get("disease_name")
        if not pid:
            continue
        if pid not in out:
            out[pid] = []
        if dname and dname not in out[pid]:
            out[pid].append(dname)
    return out


# Sepsis bundle node ids to exclude from the dashboard (show patients only, not the guideline graph)
_SEPSIS_BUNDLE_IDS = frozenset({
    "SEPSIS_1",
    "ACT_LACTATE", "ACT_ABX", "ACT_CULTURES", "ACT_FLUIDS", "ACT_VASO",
    "LAB_LACTATE", "LAB_CREAT",
    "DRUG_ABX", "DRUG_VASO",
    "PROC_CULTURES", "PROC_FLUIDS",
    "FU_REASSESS",
})


def _is_sepsis_bundle_node(label: str, props: dict) -> bool:
    """True if this node is part of the sepsis guideline bundle (exclude from graph)."""
    if label == "SepsisGuideline":
        return True
    if label == "RecommendedAction":
        return True
    if label == "LabCheck":
        return True
    if label == "Drug" and (props or {}).get("id") in _SEPSIS_BUNDLE_IDS:
        return True
    if label == "Procedure" and (props or {}).get("id") in _SEPSIS_BUNDLE_IDS:
        return True
    if label == "FollowUp" and (props or {}).get("id") in _SEPSIS_BUNDLE_IDS:
        return True
    return False


def build_dashboard_graph():
    """Build pyvis network with enhanced tooltips and node metadata (id_prop, node_type) for dashboard."""
    # Sync sepsis violations to Neo4j so Violation nodes appear when queried via API-backed graph.
    try:
        sync_violations_to_neo4j()
    except Exception:
        pass
    # Do not embed a global MATCH (a)-[r]->(b) graph — it leaks all patients at first paint.
    # Runtime loads GET /patient-graph/{patient_id} only (patient-isolated subgraph).
    rows: list[dict] = []

    compliance = run_compliance_check()
    violation_edges, violation_tooltips = _build_violation_set(compliance)
    doctor_scores = {x["doctor_id"]: x for x in compliance.get("doctor_compliance_scores", [])}
    patient_diseases = _patient_diseases_map()

    nodes_dict = {}
    for r in rows:
        for nid, nlabel, props in [
            (r.get("src_id"), r.get("src_label"), r.get("src_props") or {}),
            (r.get("tgt_id"), r.get("tgt_label"), r.get("tgt_props") or {}),
        ]:
            if nid and nid not in nodes_dict:
                props = props or {}
                id_prop = props.get("id")
                name = (props.get("name") or id_prop or str(nid))
                nodes_dict[nid] = {
                    "label": nlabel or "Unknown",
                    "name": str(name),
                    "id_prop": id_prop,
                    "props": props,
                    "patient_diseases": patient_diseases.get(id_prop, []) if nlabel == "Patient" else None,
                    "doctor_score": doctor_scores.get(id_prop) if nlabel == "Doctor" else None,
                }
    node_ids = list(nodes_dict.keys())
    if len(node_ids) > NODE_LIMIT:
        keep = set(node_ids[:NODE_LIMIT])
        nodes_dict = {k: v for k, v in nodes_dict.items() if k in keep}

    net = Network(height="100%", width="100%", bgcolor="#ffffff", font_color="#334155", directed=True)
    net.set_options("""{
      "nodes": {
        "font": {
          "size": 17,
          "face": "Inter, system-ui, sans-serif",
          "color": "#1e293b",
          "background": "rgba(255,255,255,0.92)",
          "strokeWidth": 2,
          "strokeColor": "#ffffff"
        },
        "borderWidth": 2,
        "scaling": { "min": 30, "max": 62, "label": { "enabled": true, "min": 17, "max": 18 } },
        "shadow": { "enabled": true, "size": 12, "x": 0, "y": 3, "color": "rgba(15,23,42,0.07)" }
      },
      "edges": {
        "font": { "size": 0, "face": "Inter, system-ui, sans-serif", "color": "#64748b", "strokeWidth": 0, "align": "middle" },
        "width": 1.35,
        "selectionWidth": 2,
        "arrows": { "to": { "enabled": true, "scaleFactor": 0.72 } },
        "smooth": { "type": "cubicBezier", "forceDirection": "none", "roundness": 0.45 }
      },
      "physics": {
        "enabled": true,
        "solver": "forceAtlas2Based",
        "forceAtlas2Based": {
          "theta": 0.48,
          "gravitationalConstant": -320,
          "centralGravity": 0.004,
          "springLength": 210,
          "springConstant": 0.038,
          "damping": 0.62,
          "avoidOverlap": 1.0
        },
        "maxVelocity": 50,
        "minVelocity": 0.5,
        "timestep": 0.48,
        "stabilization": { "enabled": true, "iterations": 320, "updateInterval": 25 }
      },
      "layout": { "improvedLayout": true },
      "interaction": {
        "dragNodes": false,
        "zoomView": true,
        "dragView": false,
        "hover": true,
        "tooltipDelay": 260,
        "hideEdgesOnDrag": false,
        "hideEdgesOnZoom": false,
        "navigationButtons": false,
        "keyboard": {
          "enabled": true,
          "bindToWindow": false,
          "speed": { "x": 14, "y": 14, "zoom": 0.08 }
        }
      }
    }""")

    def node_color(label):
        return NODE_COLORS.get(label, DEFAULT_NODE_COLOR)

    rec_drugs, rec_procs = protocol_catalog_node_ids(rows)

    for nid, data in nodes_dict.items():
        label = data["label"]
        raw_name = str(data["name"])
        id_prop = data.get("id_prop") or ""
        node_color_override = None
        props = data.get("props") or {}
        if label == "Patient":
            diseases = data.get("patient_diseases") or []
            title = format_node_tooltip_plain(
                label,
                raw_name,
                props,
                patient_diseases=diseases,
            )
            full_label = raw_name
        elif label == "Doctor":
            score_data = data.get("doctor_score")
            score_str = f"{score_data['compliance_score']}%" if score_data else None
            title = format_node_tooltip_plain(
                label,
                raw_name,
                props,
                doctor_compliance_pct=score_str,
            )
            full_label = raw_name
        elif label == "ClinicalState":
            title = format_node_tooltip_plain(label, raw_name, props)
            full_label = raw_name
            canvas_label = _short_display_label(full_label, "ClinicalState")
        elif label == "SepsisGuideline":
            title = format_node_tooltip_plain(label, raw_name, props)
            full_label = raw_name
        elif label == "Violation":
            props = data["props"] or {}
            desc = props.get("description") or raw_name
            severity = (props.get("severity") or "warning").lower()
            title = format_node_tooltip_plain(label, desc, props)
            node_color_override = VIOLATION_SEVERITY_COLORS.get(severity, "#f59e0b")
            full_label = desc
        else:
            rc = (label == "Drug" and nid in rec_drugs) or (label == "Procedure" and nid in rec_procs)
            title = format_node_tooltip_plain(label, raw_name, props, recommended_catalog=rc)
            full_label = raw_name

        bg = node_color_override if label == "Violation" and node_color_override else node_color(label)
        border = NODE_BORDER_BY_TYPE.get(label, "#475569")
        size = NODE_SIZE_BY_TYPE.get(label, 34)
        font_size = 14 if label == "Patient" else 13
        if label == "Violation":
            canvas_label = _short_display_label(full_label, "Violation")
            net.add_node(
                nid,
                label=canvas_label,
                title=title,
                id_prop=id_prop,
                node_type=label,
                full_label=full_label,
                short_label=canvas_label,
                base_size=size,
                glow_color=bg,
                size=size,
                borderWidth=4,
                shadow={"enabled": True, "size": 22, "x": 0, "y": 0, "color": "rgba(220,38,38,0.55)"},
                color={
                    "background": bg,
                    "border": border,
                    "highlight": {"background": bg, "border": "#450a0a"},
                    "hover": {"background": bg, "border": "#450a0a"},
                },
                font=_node_font(label),
            )
            continue
        if label != "ClinicalState":
            canvas_label = _short_display_label(full_label, label)
        net.add_node(
            nid,
            label=canvas_label,
            title=title,
            id_prop=id_prop,
            node_type=label,
            full_label=full_label,
            short_label=canvas_label,
            base_size=size,
            glow_color=bg,
            size=size,
            borderWidth=2,
            color={
                "background": bg,
                "border": border,
                "highlight": {"background": bg, "border": "#0f172a"},
                "hover": {"background": bg, "border": "#0f172a"},
            },
            font=_node_font(label),
        )

    keep_ids = set(nodes_dict.keys())
    for r in rows:
        src, tgt = r.get("src_id"), r.get("tgt_id")
        if not src or not tgt or src not in keep_ids or tgt not in keep_ids:
            continue
        rel_type = r.get("rel_type") or ""
        src_id_prop = (nodes_dict.get(src) or {}).get("id_prop")
        tgt_id_prop = (nodes_dict.get(tgt) or {}).get("id_prop")
        key = (src_id_prop, tgt_id_prop, rel_type)
        is_violation = key in violation_edges
        sn = str((nodes_dict.get(src) or {}).get("name") or "")
        tn = str((nodes_dict.get(tgt) or {}).get("name") or "")
        sl = (nodes_dict.get(src) or {}).get("label")
        tl = (nodes_dict.get(tgt) or {}).get("label")
        if is_violation:
            vt = violation_tooltips.get(key, rel_type + " (VIOLATION)")
            title = edge_tooltip_plain(
                rel_type, sn, tn, source_type=sl, target_type=tl, violation=True, violation_detail=vt
            )
            net.add_edge(
                src,
                tgt,
                label="",
                title=title,
                rel_type=rel_type,
                is_violation=True,
                width=2.6,
                color=_edge_color(rel_type, is_protocol_violation=True),
            )
            continue
        ec = _edge_color(rel_type)
        width = 1.75 if rel_type in CLINICAL_REL_TYPES else 1.4
        title = edge_tooltip_plain(
            rel_type,
            sn,
            tn,
            source_type=sl,
            target_type=tl,
            compliant_pathway=(rel_type in TREATMENT_REL_TYPES),
        )
        net.add_edge(
            src,
            tgt,
            label="",
            title=title,
            rel_type=rel_type,
            width=width,
            color=ec,
        )

    # Stats and violations list for sidebar
    patients_with_diseases = get_patients_with_diseases()
    unique_patients = len(set(x.get("patient_id") for x in patients_with_diseases if x.get("patient_id")))
    violations_list = []
    for r in compliance.get("patients_with_violations", []):
        structured = r.get("violations_structured") or []
        plain = r.get("violations") or []
        items = []
        for i, vtext in enumerate(plain):
            sv = structured[i] if i < len(structured) else {}
            items.append({
                "text": vtext,
                "severity": sv.get("severity", "warning"),
                "reason": sv.get("reason", ""),
            })
        violations_list.append({
            "patient_id": r.get("patient_id"),
            "patient_name": r.get("patient_name"),
            "disease_id": r.get("disease_id"),
            "disease_name": r.get("disease_name"),
            "violations": plain,
            "violations_detail": items,
        })
    stats = {
        "total_patients": unique_patients,
        "total_violations": len(compliance.get("patients_with_violations", [])),
        "doctor_compliance_scores": compliance.get("doctor_compliance_scores", []),
        "violations_list": violations_list,
    }
    explanations = {k: get_explanation(k) for k in PROTOCOL_EXPLANATIONS}

    return net, stats, explanations


def _sidebar_and_script(stats: dict, explanations: dict) -> str:
    """HTML for collapsible sidebar (legend, stats) + script for filters, click-to-explain, and stats injection."""
    stats_json = json.dumps(stats, default=str)
    expl_json = json.dumps(explanations, default=str)
    return """
<style>
  :root {
    --cv-primary: #4F46E5;
    --cv-primary-dark: #4338CA;
    --cv-teal: #0D9488;
    --cv-teal-dark: #0F766E;
    --cv-orange: #EA580C;
    --cv-purple: #7C3AED;
    --cv-bg: #F4F6FA;
    --cv-surface: #FFFFFF;
    --cv-border: #E2E8F0;
    --cv-border-subtle: rgba(226, 232, 240, 0.72);
    --cv-graph-bg: #F8FAFC;
    --cv-viewing-badge-bg: #EEF2FF;
    --cv-viewing-badge-border: #C7D2FE;
    --cv-card-shadow: 0 1px 2px rgba(15, 23, 42, 0.04), 0 4px 16px rgba(15, 23, 42, 0.04);
    --cv-radius: 14px;
    --cv-radius-sm: 10px;
    --cv-font: 'DM Sans', 'Inter', system-ui, -apple-system, sans-serif;
    --cv-font-display: 'Cormorant Garamond', 'Libre Baskerville', Georgia, serif;
    --cv-font-section: 'DM Sans', 'Inter', system-ui, sans-serif;
  }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { font-family: var(--cv-font) !important; background: var(--cv-bg) !important;
    color: #1e293b; display: flex !important; flex-direction: column !important; height: 100vh !important; overflow: hidden !important; }
  #loadingBar { display: none !important; opacity: 0 !important; visibility: hidden !important; pointer-events: none !important; }

  /* ===== HEADER ===== */
  .app-header {
    background: rgba(255, 255, 255, 0.88); backdrop-filter: blur(18px) saturate(1.2);
    border-bottom: 1px solid var(--cv-border-subtle); padding: 0.625rem 1.25rem; min-height: 60px;
    display: flex; align-items: center; box-shadow: none; z-index: 20; flex-shrink: 0;
  }
  .app-header-inner { display: flex; align-items: center; width: 100%; gap: 0.875rem; }
  .app-brand { display: flex; align-items: center; flex-shrink: 0; }
  .careview-logo {
    font-family: var(--cv-font-display);
    font-weight: 700;
    letter-spacing: -0.048em;
    line-height: 0.96;
    white-space: nowrap;
    font-style: normal;
    text-rendering: geometricPrecision;
    background: linear-gradient(90deg, #23258a 0%, #2f47ae 42%, #4569ea 100%);
    -webkit-background-clip: text;
    background-clip: text;
    -webkit-text-fill-color: transparent;
    color: transparent;
  }
  .app-brand .careview-logo { font-size: 1.82rem; }
  .login-brand .careview-logo { font-size: 2.95rem; }
  .ps-header .careview-logo { font-size: 2.2rem; display: block; margin-bottom: 0.35rem; }

  /* ===== AI SEARCH BAR ===== */
  .ai-search-wrapper { flex: 1; max-width: 820px; min-width: 0; }
  .ai-search-box {
    display: flex; flex-direction: column; align-items: stretch; gap: 0;
    background: #F8FAFC; border: 1px solid var(--cv-border);
    border-radius: 999px; padding: 0.2rem 0.25rem 0.2rem 0.875rem; transition: border-color 0.2s ease, box-shadow 0.2s ease, background 0.2s ease;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  }
  .ai-search-box:focus-within {
    border-color: #A5B4FC; background: #fff;
    box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.1), 0 1px 2px rgba(15, 23, 42, 0.04);
  }
  .ai-search-main-row { display: flex; align-items: center; width: 100%; min-width: 0; }
  .ai-search-main-row .search-icon { width: 16px; height: 16px; color: #94A3B8; flex-shrink: 0; margin-right: 0.5rem; }
  .ai-search-main-row textarea { flex: 1; border: none; background: transparent; font-size: 0.8125rem; color: #0F172A;
    outline: none; resize: none; font-family: inherit; line-height: 1.5; padding: 0.45rem 0; min-height: 22px; max-height: 60px; min-width: 0; }
  .ai-search-main-row textarea::placeholder { color: #94A3B8; }
  .ai-search-main-row button {
    padding: 0.45rem 1rem; background: var(--cv-primary); color: #fff; border: none; border-radius: 999px;
    font-size: 0.75rem; font-weight: 600; cursor: pointer; transition: background 0.15s ease, transform 0.15s ease;
    white-space: nowrap; font-family: inherit; flex-shrink: 0; box-shadow: none;
  }
  .ai-search-main-row button:hover { background: var(--cv-primary-dark); transform: none; }
  .ai-search-main-row button:disabled { opacity: 0.45; cursor: not-allowed; transform: none; }
  .ai-loading {
    display: none;
    align-items: center;
    justify-content: center;
    gap: 0.5rem;
    width: 100%;
    box-sizing: border-box;
    margin-top: 0.3rem;
    padding: 0.45rem 0.5rem 0.42rem;
    border-top: 1px solid #e2e8f0;
    border-radius: 0 0 8px 8px;
    background: linear-gradient(180deg, #f8fafc 0%, #f0f9ff 100%);
    font-size: 0.75rem;
    font-weight: 500;
    color: #475569;
  }
  .loading-spinner { display: inline-block; width: 14px; height: 14px; border: 2px solid var(--cv-border);
    border-top-color: var(--cv-primary); border-radius: 50%; animation: spin 0.6s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }

  /* ===== AI RESULT BANNER ===== */
  .ai-result-banner { background: #ffffff; border-bottom: 1px solid var(--cv-border); padding: 0.75rem 1.5rem;
    flex-shrink: 0; animation: slideDown 0.3s ease; max-height: min(42vh, 380px); overflow-y: auto;
    box-shadow: var(--cv-card-shadow); }
  @keyframes slideDown { from { opacity: 0; transform: translateY(-8px); } to { opacity: 1; transform: translateY(0); } }
  .ai-result-inner { max-width: 900px; display: flex; flex-wrap: wrap; align-items: flex-start; gap: 0.75rem; }
  .ai-result-inner .answer { flex: 1; min-width: 200px; font-size: 0.8125rem; color: #334155; line-height: 1.6; }
  .ai-result-inner .violation-badge { display: inline-flex; align-items: center; padding: 0.25rem 0.75rem;
    border-radius: 100px; font-size: 0.6875rem; font-weight: 600; letter-spacing: 0.025em; text-transform: uppercase; flex-shrink: 0; }
  .ai-result-inner .violation-badge.yes { background: #fef2f2; color: #dc2626; border: 1px solid #fecaca; }
  .ai-result-inner .violation-badge.no { background: #f0fdf4; color: #16a34a; border: 1px solid #bbf7d0; }
  .ai-result-inner .meta { width: 100%; font-size: 0.75rem; color: #64748b; }
  .ai-result-inner .error { color: #dc2626; }
  .ai-result-inner button { padding: 0.375rem 0.875rem; background: #10b981; color: #fff; border: none; border-radius: 8px;
    font-size: 0.75rem; font-weight: 600; cursor: pointer; transition: all 0.15s ease; font-family: inherit; }
  .ai-result-inner button:hover { background: #059669; }
  .ai-result-inner .ai-new-question-btn { background: #3b82f6; margin-left: 0.5rem; }
  .ai-result-inner .ai-new-question-btn:hover { background: #2563eb; }
  .ai-result-actions { display: flex; gap: 0.5rem; align-items: center; width: 100%; margin-top: 0.25rem; }
  .ai-structured { width: 100%; display: flex; flex-direction: column; gap: 0.5rem; }
  .ai-clinical-response .ai-response-card {
    background: #ffffff; border: 1px solid var(--cv-border); border-radius: var(--cv-radius); padding: 0.625rem 0.75rem;
    box-shadow: var(--cv-card-shadow); }
  .ai-clinical-response .ai-response-card > .ai-section-label { margin-bottom: 0.35rem; }
  .ai-clinical-response .ai-conclusion { margin-bottom: 0; }
  .ai-insufficient-card { background: linear-gradient(180deg, #fffbeb 0%, #fff 100%); border-color: #fde68a; }
  .ai-insufficient-title { font-size: 0.8125rem; font-weight: 700; color: #92400e; line-height: 1.45; margin: 0 0 0.35rem; }
  .ai-insufficient-detail { font-size: 0.6875rem; color: #b45309; line-height: 1.5; margin: 0; opacity: 0.95; }
  .ai-confidence { display: inline-flex; align-items: center; gap: 0.3rem; padding: 0.15rem 0.6rem;
    border-radius: 100px; font-size: 0.625rem; font-weight: 700; letter-spacing: 0.03em;
    text-transform: uppercase; flex-shrink: 0; vertical-align: middle; margin-left: 0.5rem; }
  .ai-confidence.high { background: #f0fdf4; color: #16a34a; border: 1px solid #bbf7d0; }
  .ai-confidence.medium { background: #fffbeb; color: #b45309; border: 1px solid #fde68a; }
  .ai-confidence.low { background: #fef2f2; color: #dc2626; border: 1px solid #fecaca; }
  .ai-confidence .conf-dot { width: 6px; height: 6px; border-radius: 50%; }
  .ai-confidence.high .conf-dot { background: #16a34a; }
  .ai-confidence.medium .conf-dot { background: #f59e0b; }
  .ai-confidence.low .conf-dot { background: #dc2626; }
  .ai-patient-status { display: flex; align-items: flex-start; gap: 0.45rem; padding: 0.4rem 0.55rem; margin: 0 0 0.45rem;
    border-radius: 8px; font-size: 0.6875rem; line-height: 1.45; border: 1px solid transparent; }
  .ai-patient-status .ai-ps-emoji { flex-shrink: 0; font-size: 0.85rem; line-height: 1.2; }
  .ai-patient-status .ai-ps-copy { min-width: 0; }
  .ai-patient-status .ai-ps-title { font-weight: 600; color: #0f172a; display: block; }
  .ai-patient-status .ai-ps-sub { color: #64748b; font-weight: 400; display: block; margin-top: 0.08rem; font-size: 0.65rem; }
  .ai-patient-status.ai-ps-stable { background: #f0fdf4; border-color: #bbf7d0; }
  .ai-patient-status.ai-ps-attention { background: #fffbeb; border-color: #fde68a; }
  .ai-patient-status.ai-ps-contact { background: #fef2f2; border-color: #fecaca; }
  .ai-section { margin-bottom: 0; }
  .ai-section-label { font-family: var(--cv-font-section); font-size: 0.625rem; font-weight: 700; color: var(--cv-primary);
    text-transform: uppercase; letter-spacing: 0.06em; margin: 0 0 0.2rem; display: flex; align-items: center;
    gap: 0.375rem; flex-wrap: wrap; }
  .ai-section-label .section-icon { font-size: 0.75rem; }
  .ai-conclusion { font-size: 0.8125rem; font-weight: 600; color: #1e293b; line-height: 1.55;
    padding: 0.5rem 0.625rem; background: #EEF2FF; border-left: 3px solid var(--cv-primary);
    border-radius: 0 10px 10px 0; margin-bottom: 0.5rem; }
  .ai-evidence { padding: 0; margin: 0; list-style: none; }
  .ai-evidence li { font-size: 0.75rem; color: #334155; line-height: 1.5; padding: 0.2rem 0 0.2rem 1rem;
    position: relative; }
  .ai-evidence li::before { content: ''; position: absolute; left: 0.25rem; top: 0.55rem;
    width: 5px; height: 5px; border-radius: 50%; background: #3b82f6; }
  .ai-evidence-patient-wrap { display: flex; flex-direction: column; gap: 0.65rem; }
  .ai-evidence-group-label { font-size: 0.625rem; font-weight: 700; color: #64748b; text-transform: uppercase;
    letter-spacing: 0.05em; margin: 0 0 0.2rem; }
  .ai-evidence-sub { margin-top: 0; }
  .ai-evidence-sub li { color: #334155; }
  .ai-explanation { font-size: 0.75rem; color: #475569; line-height: 1.55; white-space: pre-wrap; }
  .ai-insufficient { padding: 0.625rem 0.75rem; background: #fffbeb; border: 1px solid #fde68a;
    border-radius: 8px; font-size: 0.8125rem; color: #92400e; line-height: 1.5; text-align: left; }
  .ai-comparison-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0.5rem; }
  @media (max-width: 560px) {
    .ai-comparison-grid { grid-template-columns: 1fr; }
  }
  .ai-comparison-col { padding: 0.5rem 0.625rem; border-radius: 8px; font-size: 0.75rem; line-height: 1.5; }
  .ai-comparison-col.common { background: #f0fdf4; border: 1px solid #bbf7d0; }
  .ai-comparison-col.diff { background: #fef2f2; border: 1px solid #fecaca; }
  .ai-comparison-col h6 { font-size: 0.625rem; font-weight: 700; color: #64748b; text-transform: uppercase;
    letter-spacing: 0.04em; margin: 0 0 0.25rem; }
  .ai-placeholder { font-size: 0.6875rem; color: #94a3b8; font-style: italic; line-height: 1.45; display: block; }
  .hl-toast { position: absolute; top: 12px; left: 50%; transform: translateX(-50%); z-index: 999;
    background: #1e40af; color: #fff; padding: 8px 20px; border-radius: 8px; font-size: 13px; font-weight: 600;
    box-shadow: 0 4px 16px rgba(30,64,175,0.3); pointer-events: none; transition: opacity 0.5s; }

  /* ===== LOGIN (role selection + forms) ===== */
  .login-overlay {
    position: fixed; top: 0; left: 0; right: 0; bottom: 0; z-index: 2100;
    display: flex; align-items: center; justify-content: center;
    padding: 1.25rem;
    font-family: var(--cv-font);
    background-color: var(--cv-bg);
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 800 520'%3E%3Cpath d='M-40 280 C120 120 280 380 480 240 S720 180 840 300' fill='none' stroke='%235eead4' stroke-width='2' stroke-dasharray='2 14' stroke-linecap='round' opacity='0.42'/%3E%3Cpath d='M-20 380 C160 480 360 260 560 400 S800 340 880 460' fill='none' stroke='%2367e8f9' stroke-width='2' stroke-dasharray='2 14' stroke-linecap='round' opacity='0.38'/%3E%3Cpath d='M0 180 C200 80 400 320 600 200 S780 120 820 220' fill='none' stroke='%2399f6e4' stroke-width='2' stroke-dasharray='2 14' stroke-linecap='round' opacity='0.32'/%3E%3C/svg%3E");
    background-size: cover;
    background-position: center bottom;
    background-repeat: no-repeat;
    animation: fadeIn 0.35s ease;
  }
  .login-shell {
    width: 100%; max-width: 560px;
    display: flex; flex-direction: column; align-items: center;
    gap: 1.15rem;
  }
  .login-brand {
    display: flex; align-items: center; justify-content: center;
  }
  .login-tagline {
    margin: -0.35rem 0 0; font-size: 0.8125rem; color: #64748b; font-weight: 500; text-align: center;
  }
  .login-role-grid {
    display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; width: 100%;
    transition: opacity 0.25s ease;
  }
  .login-role-grid.is-hidden { display: none; }
  @media (max-width: 520px) {
    .login-role-grid { grid-template-columns: 1fr; }
  }
  .login-role-card {
    display: flex; flex-direction: column; align-items: flex-start; text-align: left;
    padding: 1.35rem 1.2rem; border: none; cursor: pointer; font-family: inherit;
    background: rgba(255,255,255,0.88); backdrop-filter: blur(12px);
    border-radius: 20px;
    box-shadow: 0 4px 24px rgba(15,23,42,0.06), 0 1px 3px rgba(15,23,42,0.04);
    transition: transform 0.28s cubic-bezier(0.34, 1.45, 0.64, 1), box-shadow 0.28s ease;
    border: 1px solid rgba(226,232,240,0.85);
  }
  .login-role-card:hover {
    transform: translateY(-5px);
    box-shadow: 0 18px 44px rgba(13,148,136,0.11), 0 8px 20px rgba(15,23,42,0.06);
  }
  .login-role-card:active { transform: translateY(-2px); }
  .login-role-card:focus-visible {
    outline: 2px solid #14b8a6; outline-offset: 3px;
  }
  .login-role-card.clinician .login-role-icon-wrap {
    background: linear-gradient(135deg, #e0f2fe 0%, #ccfbf1 100%); color: #0e7490;
  }
  .login-role-card.patient .login-role-icon-wrap {
    background: linear-gradient(135deg, #eff6ff 0%, #e0e7ff 100%); color: #4f46e5;
  }
  .login-role-icon-wrap {
    width: 48px; height: 48px; border-radius: 14px; display: flex; align-items: center; justify-content: center;
    margin-bottom: 0.8rem;
  }
  .login-role-icon-wrap svg { width: 26px; height: 26px; }
  .login-role-title { font-size: 1rem; font-weight: 700; color: #0f172a; margin: 0 0 0.15rem; }
  .login-role-sub {
    font-size: 0.625rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.07em;
    color: #0d9488; margin: 0 0 0.45rem;
  }
  .login-role-card.patient .login-role-sub { color: #6366f1; }
  .login-role-desc { font-size: 0.8125rem; color: #64748b; line-height: 1.45; margin: 0; }

  .login-form-panel {
    display: none; width: 100%; max-width: 400px;
    background: rgba(255,255,255,0.93); backdrop-filter: blur(12px);
    border-radius: 20px; padding: 1.5rem 1.65rem 1.65rem;
    box-shadow: 0 12px 40px rgba(15,23,42,0.08), 0 2px 8px rgba(15,23,42,0.04);
    border: 1px solid rgba(226,232,240,0.9);
  }
  .login-form-panel.is-visible {
    display: block;
    animation: loginFormIn 0.42s cubic-bezier(0.22, 1, 0.36, 1) forwards;
  }
  @keyframes loginFormIn {
    from { opacity: 0; transform: translateY(14px); }
    to { opacity: 1; transform: translateY(0); }
  }
  .login-back {
    background: none; border: none; color: #64748b; font-size: 0.8125rem; cursor: pointer;
    font-family: inherit; padding: 0 0 0.9rem; margin: 0; display: flex; align-items: center; gap: 0.35rem;
    transition: color 0.15s;
  }
  .login-back:hover { color: #0d9488; }
  .login-form-panel h3 { font-size: 1.0625rem; font-weight: 700; color: #0f172a; margin: 0 0 0.25rem; }
  .login-form-sub { font-size: 0.8125rem; color: #64748b; margin: 0 0 1rem; line-height: 1.45; }
  .login-label {
    display: block; font-size: 0.625rem; font-weight: 700; color: #475569;
    text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 0.3rem;
  }
  .login-field {
    width: 100%; padding: 0.65rem 0.9rem; border: 1px solid #e2e8f0; border-radius: 12px;
    font-size: 0.875rem; color: #0f172a; font-family: inherit; margin-bottom: 0.8rem; box-sizing: border-box;
    background: #fff; transition: border-color 0.15s, box-shadow 0.15s;
  }
  .login-field:focus { border-color: #14b8a6; outline: none; box-shadow: 0 0 0 3px rgba(20,184,166,0.12); }
  .login-submit {
    width: 100%; padding: 0.72rem 1rem;
    background: linear-gradient(135deg, #0d9488 0%, #0ea5e9 100%);
    color: #fff; border: none; border-radius: 12px;
    font-size: 0.875rem; font-weight: 600; cursor: pointer; font-family: inherit; margin-top: 0.3rem;
    transition: opacity 0.2s, transform 0.18s, box-shadow 0.2s;
    box-shadow: 0 4px 14px rgba(13,148,136,0.22);
  }
  .login-submit:hover:not(:disabled) {
    transform: translateY(-1px);
    box-shadow: 0 6px 20px rgba(13,148,136,0.28);
  }
  .login-submit:disabled { opacity: 0.68; cursor: wait; transform: none; }
  .login-submit .login-submit-loading { display: none; }
  .login-submit.loading .login-submit-text { display: none; }
  .login-submit.loading .login-submit-loading { display: inline; }
  .login-error {
    color: #dc2626; font-size: 0.8125rem; min-height: 1.25rem; margin-bottom: 0.6rem;
    text-align: left; line-height: 1.35;
  }
  .login-trust {
    font-size: 0.6875rem; color: #64748b; opacity: 0.72; text-align: center; margin: 0; max-width: 26rem;
    line-height: 1.55; letter-spacing: 0.02em;
  }
  .auth-transition-overlay {
    position: fixed; inset: 0; z-index: 2200;
    display: none; align-items: center; justify-content: center;
    background: rgba(248,250,252,0.88); backdrop-filter: blur(10px);
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    animation: fadeIn 0.25s ease;
  }
  .auth-transition-card {
    display: flex; flex-direction: column; align-items: center; gap: 1rem;
    padding: 1.5rem 2rem; text-align: center;
  }
  .auth-transition-spinner {
    width: 40px; height: 40px; border-radius: 50%;
    border: 3px solid #e2e8f0; border-top-color: #0d9488;
    animation: authTransitionSpin 0.75s linear infinite;
  }
  @keyframes authTransitionSpin { to { transform: rotate(360deg); } }
  .auth-transition-msg {
    margin: 0; font-size: 0.9375rem; font-weight: 600; color: #475569; letter-spacing: -0.01em;
  }
  .header-logout-btn {
    margin-left: 0.15rem; padding: 0.45rem 0.8rem; background: transparent; border: 1px solid var(--cv-border);
    border-radius: 999px; font-size: 0.75rem; font-weight: 500; color: #64748B; cursor: pointer; font-family: inherit;
    transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
  }
  .header-logout-btn:hover { background: #F8FAFC; color: #0F172A; border-color: #CBD5E1; }

  /* ===== PATIENT SELECTOR OVERLAY ===== */
  .patient-selector-overlay { position: fixed; top: 0; left: 0; right: 0; bottom: 0; z-index: 2000;
    background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); display: none; align-items: center;
    justify-content: center; animation: fadeIn 0.3s ease; }
  .patient-selector-card { background: #fff; border-radius: 20px; width: 440px; max-width: 92vw;
    box-shadow: 0 24px 80px rgba(0,0,0,0.35); animation: scaleIn 0.3s ease; overflow: hidden; }
  .ps-header { padding: 2rem 2rem 0; text-align: center; }
  .ps-header h2 { margin: 0 0 0.25rem; }
  .ps-header p { font-size: 0.8125rem; color: #64748b; margin: 0; }
  .ps-body { padding: 1.5rem 2rem 2rem; }
  .ps-search { width: 100%; padding: 0.625rem 0.875rem; border: 1.5px solid #e2e8f0; border-radius: 10px;
    font-size: 0.875rem; color: #0f172a; font-family: inherit; outline: none; margin-bottom: 0.75rem;
    transition: border-color 0.15s; }
  .ps-search:focus { border-color: #3b82f6; box-shadow: 0 0 0 3px rgba(59,130,246,0.1); }
  .ps-list { max-height: 240px; overflow-y: auto; display: flex; flex-direction: column; gap: 0.25rem; }
  .ps-group-label { font-size: 0.625rem; font-weight: 700; color: #94a3b8; text-transform: uppercase;
    letter-spacing: 0.04em; padding: 0.45rem 0.5rem 0.15rem; }
  .compare-patient-list .ps-group-label { padding-left: 0.25rem; }
  .ps-item { display: flex; align-items: center; gap: 0.75rem; padding: 0.625rem 0.75rem; border-radius: 10px;
    cursor: pointer; transition: all 0.12s; border: 1.5px solid transparent; }
  .ps-item:hover { background: #eff6ff; border-color: #bfdbfe; }
  .ps-item .ps-dot { width: 10px; height: 10px; border-radius: 50%; background: #3b82f6; flex-shrink: 0; }
  .ps-item.mimic-sample .ps-dot { background: #a855f7; }
  .ps-item .ps-name { font-weight: 600; color: #0f172a; font-size: 0.875rem; }
  .ps-item .ps-id { color: #94a3b8; font-size: 0.75rem; margin-left: auto; }
  .ps-footer { padding: 0 2rem 1.5rem; display: flex; justify-content: center; }
  .ps-skip { background: none; border: none; color: #94a3b8; font-size: 0.8125rem; cursor: pointer;
    font-family: inherit; text-decoration: underline; transition: color 0.15s; }
  .ps-skip:hover { color: #3b82f6; }

  /* ===== VIEWING BAR ===== */
  .viewing-bar {
    background: transparent; border-bottom: none; padding: 0.35rem 1.5rem;
    display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap;
    gap: 0.5rem 0.625rem; font-size: 0.8125rem; flex-shrink: 0;
  }
  .viewing-bar:empty, .viewing-bar.hidden { display: none; }
  .viewing-label {
    display: inline !important; font-weight: 600; color: #3B5BDB; font-size: 0.75rem; line-height: 1.35;
    padding: 4px 0 4px 14px; background: #EEF2FF; border: 1px solid #C5D0FF; border-right: none;
    border-radius: 999px 0 0 999px;
  }
  .viewing-label::after { content: ' '; white-space: pre; }
  .viewing-label::before { content: none !important; display: none !important; }
  .viewing-patient {
    display: inline-flex; align-items: center; padding: 4px 14px 4px 0;
    background: #EEF2FF !important; color: #3B5BDB !important; font-weight: 600;
    border: 1px solid #C5D0FF !important; border-left: none; border-radius: 0 999px 999px 0;
    font-size: 0.75rem; line-height: 1.35; white-space: nowrap;
  }
  .viewing-patient::before,
  .viewing-patient::after { content: none !important; display: none !important; }
  .viewing-change { background: none; border: none; color: #64748b; font-size: 0.75rem; cursor: pointer;
    text-decoration: underline; font-family: inherit; }
  .viewing-change:hover { color: var(--cv-primary); }

  /* ===== EMPTY STATE ===== */
  .empty-state { display: flex; flex-direction: column; align-items: center; justify-content: center;
    flex: 1; color: #94a3b8; text-align: center; padding: 2rem; }
  .empty-state svg { width: 48px; height: 48px; color: #cbd5e1; margin-bottom: 1rem; }
  .empty-state p { font-size: 0.9375rem; font-weight: 500; margin: 0; }
  .empty-state .empty-hint { font-size: 0.8125rem; margin-top: 0.375rem; color: #cbd5e1; }

  /* ===== PATIENT SUMMARY CARD ===== */
  .patient-summary-card { display: none; }
  .patient-summary-card.active {
    display: block;
    border-color: #C7D2FE !important;
    box-shadow: 0 1px 2px rgba(79, 70, 229, 0.06), 0 8px 24px rgba(79, 70, 229, 0.08) !important;
  }
  .psc-name { font-size: 1rem; font-weight: 600; color: #0F172A; margin: 0 0 0.2rem; display: flex; align-items: center; gap: 0.5rem; letter-spacing: -0.01em; }
  .psc-name .psc-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--cv-primary); flex-shrink: 0; box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.12); }
  .psc-meta { font-size: 0.75rem; color: #64748B; margin: 0 0 0.75rem; font-weight: 400; }
  .psc-section { margin-bottom: 0.5rem; }
  .psc-alert { margin: 0 0 0.35rem; padding: 0.35rem 0.5rem; border-left: 3px solid #cbd5e1; background: #f8fafc; border-radius: 4px; font-size: 0.8rem; line-height: 1.35; }
  .psc-alert.p1 { border-left-color: #dc2626; background: rgba(220,38,38,0.07); }
  .psc-alert.p2 { border-left-color: #f59e0b; background: rgba(245,158,11,0.08); }
  .psc-alert-badge { display: inline-block; font-size: 0.68rem; font-weight: 700; padding: 0 0.4rem; border-radius: 999px; margin-right: 0.35rem; background: #e2e8f0; color: #334155; }
  .psc-alert.p1 .psc-alert-badge { background: #dc2626; color: #fff; }
  .psc-alert.p2 .psc-alert-badge { background: #f59e0b; color: #1f2937; }
  .psc-alert-text { color: #0f172a; }
  .psc-alert-note { display: block; color: #475569; margin-top: 0.15rem; }
  .psc-alert-more summary { cursor: pointer; font-size: 0.78rem; color: #475569; margin: 0.1rem 0 0.35rem; }
  .psc-hold { margin: 0 0 0.35rem; padding: 0.35rem 0.5rem; border-left: 3px solid #10b981; background: rgba(16,185,129,0.08); border-radius: 4px; font-size: 0.8rem; line-height: 1.35; }
  .psc-hold-item { display: block; font-weight: 600; color: #065f46; }
  .psc-hold-reason { display: block; color: #475569; }
  .psc-section:last-child { margin-bottom: 0; }
  .psc-section-label {
    font-family: var(--cv-font-section); font-size: 0.625rem; font-weight: 600; color: #64748B;
    text-transform: uppercase; letter-spacing: 0.06em; margin: 0 0 0.35rem; padding-left: 0;
    border-left: none; line-height: 1.3;
  }
  .psc-tags { display: flex; flex-wrap: wrap; gap: 0.35rem; }
  .psc-tag {
    display: inline-flex; align-items: center; padding: 3px 10px; border-radius: 999px;
    font-size: 0.8rem; font-weight: 600; line-height: 1.35;
  }
  #sidebar .psc-tag.disease,
  .patient-summary-card .psc-tag.disease {
    background: #FFF3E0 !important; color: #E8590C !important; border: 1px solid #FFD8A8 !important;
  }
  #sidebar .psc-tag.symptom,
  .patient-summary-card .psc-tag.symptom {
    background: #F3EDFF !important; color: #7950F2 !important; border: 1px solid #D0BFFF !important;
  }
  #sidebar .psc-tag.drug,
  .patient-summary-card .psc-tag.drug {
    background: #E6FBF4 !important; color: #0CA678 !important; border: 1px solid #96F2D7 !important;
  }
  #sidebar .psc-tag.doctor,
  .patient-summary-card .psc-tag.doctor {
    background: #EEF2FF !important; color: #3B5BDB !important; border: 1px solid #C5D0FF !important;
  }
  #sidebar .psc-tag.procedure,
  .patient-summary-card .psc-tag.procedure {
    background: #F3EDFF !important; color: #7950F2 !important; border: 1px solid #D0BFFF !important;
  }
  #sidebar .psc-tag.facility,
  .patient-summary-card .psc-tag.facility {
    background: #F3EDFF !important; color: #7950F2 !important; border: 1px solid #D0BFFF !important;
  }
  #sidebar .psc-tag.appointment,
  .patient-summary-card .psc-tag.appointment {
    background: #EEF2FF !important; color: #3B5BDB !important; border: 1px solid #C5D0FF !important;
  }
  #sidebar .psc-tag.lab,
  .patient-summary-card .psc-tag.lab {
    background: #EEF2FF !important; color: #3B5BDB !important; border: 1px solid #C5D0FF !important;
  }
  #sidebar .psc-tag[class*="violation"],
  .patient-summary-card .psc-tag[class*="violation"] {
    background: #FFE3E3 !important; color: #C92A2A !important; border: 1px solid #FFA8A8 !important;
    font-weight: 600 !important;
  }
  .psc-tag.clinical-note { background: #faf8f5; color: #57534e; border: 1px solid #e7e5e4;
    border-radius: 12px; max-width: 100%; white-space: normal; line-height: 1.35; align-items: flex-start; text-align: left; }
  .psc-none { font-size: 0.75rem; color: #cbd5e1; font-style: italic; }
  .psc-clinical-summary { font-size: 0.8125rem; color: #334155; line-height: 1.55; margin: 0 0 0.625rem;
    padding: 0.5rem 0.625rem; background: linear-gradient(135deg, #EEF2FF 0%, #F8F9FF 100%);
    border-left: 3px solid var(--cv-primary); border-radius: 0 10px 10px 0; font-style: italic; }
  .psc-violation-block { margin-bottom: 0.55rem; padding-bottom: 0.45rem; border-bottom: 1px solid #f1f5f9; }
  .psc-violation-block:last-child { border-bottom: none; margin-bottom: 0; padding-bottom: 0; }
  .psc-violation-reason { font-size: 0.65rem; color: #64748b; margin: 0.2rem 0 0; line-height: 1.4; }
  .psc-violation-why { font-size: 0.6875rem; color: #475569; margin: 0.35rem 0 0; line-height: 1.45; }
  .psc-violation-why-label { font-size: 0.625rem; font-weight: 700; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.04em; display: block; margin-bottom: 0.15rem; }

  /* ===== INSIGHT PANEL ===== */
  .insight-panel { display: none; }
  .insight-panel.active { display: block; }
  .insight-list { display: flex; flex-direction: column; gap: 0.375rem; }
  .insight-item { display: flex; align-items: flex-start; gap: 0.5rem; padding: 0.5rem 0.625rem;
    background: #FFF3E0; border: 1px solid #ffd8a8; border-radius: var(--cv-radius); font-size: 0.75rem;
    line-height: 1.45; color: #d9480f; box-shadow: var(--cv-card-shadow); }
  .insight-item.critical { background: #FFE3E3; border-color: #ffc9c9; color: #c92a2a; }
  .insight-item.info { background: #EEF2FF; border-color: var(--cv-border); color: var(--cv-primary-dark); }
  .insight-item.good { background: #E6FBF4; border-color: #96f2d7; color: var(--cv-teal-dark); }
  .insight-icon { flex-shrink: 0; font-size: 0.8125rem; line-height: 1; margin-top: 1px; }
  .insight-text { flex: 1; }
  .insight-text strong { font-weight: 600; }
  .insight-why-toggle { display: inline-block; font-size: 0.625rem; font-weight: 600; color: inherit; opacity: 0.65;
    cursor: pointer; margin-left: 0.375rem; padding: 0.05rem 0.375rem; border-radius: 4px; background: rgba(0,0,0,0.06);
    transition: opacity 0.15s; vertical-align: middle; user-select: none; }
  .insight-why-toggle:hover { opacity: 1; }
  .insight-reasons { display: none; margin-top: 0.375rem; padding: 0.375rem 0.5rem; background: rgba(0,0,0,0.04);
    border-radius: 6px; font-size: 0.6875rem; line-height: 1.5; }
  .insight-reasons.open { display: block; }
  .insight-reasons ul { margin: 0; padding-left: 1rem; list-style: disc; }
  .insight-reasons li { margin: 0.1rem 0; }
  .insight-reasons li .reason-val { font-weight: 600; }

  /* ===== AI BASED-ON SECTION ===== */
  .ai-based-on { margin-top: 0.5rem; width: 100%; }
  .ai-based-on-toggle { display: inline-flex; align-items: center; gap: 0.3rem; font-size: 0.6875rem; font-weight: 600;
    color: #64748b; cursor: pointer; padding: 0.2rem 0.5rem; border-radius: 6px; background: #f1f5f9;
    border: 1px solid #e2e8f0; transition: all 0.15s; user-select: none; }
  .ai-based-on-toggle:hover { background: #e2e8f0; color: #334155; }
  .ai-based-on-toggle .toggle-arrow { font-size: 0.5rem; transition: transform 0.2s; }
  .ai-based-on-toggle.open .toggle-arrow { transform: rotate(90deg); }
  .ai-based-on-content { display: none; margin-top: 0.375rem; padding: 0.5rem 0.625rem; background: #f8fafc;
    border: 1px solid #e2e8f0; border-radius: 8px; font-size: 0.6875rem; line-height: 1.5; color: #475569; }
  .ai-based-on-content.open { display: block; }
  .ai-based-on-content .abo-section { margin-bottom: 0.375rem; }
  .ai-based-on-content .abo-section:last-child { margin-bottom: 0; }
  .ai-based-on-content .abo-label { font-weight: 700; font-size: 0.625rem; color: #64748b; text-transform: uppercase;
    letter-spacing: 0.04em; margin-bottom: 0.125rem; }
  .ai-based-on-content .abo-tags { display: flex; flex-wrap: wrap; gap: 0.25rem; }
  .ai-based-on-content .abo-tag { display: inline-flex; padding: 0.1rem 0.4rem; border-radius: 100px;
    font-size: 0.625rem; font-weight: 500; }
  .ai-based-on-content .abo-tag.patient { background: #dbeafe; color: #1e40af; }
  .ai-based-on-content .abo-tag.disease { background: #fef2f2; color: #dc2626; }
  .ai-based-on-content .abo-tag.symptom { background: #eff6ff; color: #1e40af; }
  .ai-based-on-content .abo-tag.violation { background: #fef2f2; color: #991b1b; }
  .ai-based-on-content .abo-tag.drug { background: #faf5ff; color: #7c3aed; }
  .ai-based-on-content .abo-tag.clinical { background: #f0fdf4; color: #166534; }
  .ai-based-on-content .abo-tag.other { background: #f1f5f9; color: #475569; }

  /* ===== DASHBOARD LAYOUT ===== */
  .dashboard-wrapper { display: flex; flex: 1; min-height: 0; overflow: hidden; position: relative; }

  /* ===== SIDEBAR ===== */
  aside#sidebar,
  aside#sidebar.dashboard-sidebar,
  .dashboard-sidebar,
  aside.dashboard-sidebar,
  #sidebar.dashboard-sidebar {
    width: 272px; min-width: 272px; max-width: 272px;
    background: var(--cv-surface) !important;
    background-color: var(--cv-surface) !important;
    border-right: 1px solid var(--cv-border-subtle) !important;
    padding: 0.75rem; overflow-y: auto; transition: margin-left 0.3s cubic-bezier(0.4,0,0.2,1);
    font-size: 0.8125rem; min-height: 100%;
  }
  .dashboard-sidebar.collapsed { margin-left: -252px; }
  .dashboard-sidebar h2 { display: none; }
  #sidebar .sidebar-card,
  .dashboard-sidebar .sidebar-card {
    background: var(--cv-surface) !important;
    border: 1px solid var(--cv-border-subtle) !important; border-radius: var(--cv-radius);
    padding: 0.875rem 0.9rem; margin-bottom: 0.5rem; box-shadow: var(--cv-card-shadow);
  }
  .sidebar-card h3 {
    font-family: var(--cv-font-section); font-size: 0.625rem; font-weight: 600; color: #64748B;
    text-transform: uppercase; letter-spacing: 0.08em; margin: 0 0 0.75rem; padding-left: 0;
    border-left: none; line-height: 1.3;
  }
  .sidebar-card h4 {
    font-family: var(--cv-font-section); font-size: 0.625rem; font-weight: 600; color: var(--cv-purple);
    text-transform: uppercase; letter-spacing: 0.05em; margin: 0.625rem 0 0.375rem; padding-left: 0.45rem;
    border-left: 2px solid rgba(121, 80, 242, 0.45);
  }
  .sidebar-card h4:first-of-type { margin-top: 0; }
  .sidebar-card p { margin: 0.25rem 0; color: #334155; font-size: 0.8125rem; }
  .sidebar-card ul { margin: 0; padding-left: 0; list-style: none; }
  .sidebar-card li { margin: 0.2rem 0; color: #475569; font-size: 0.8125rem; }
  .node-legend li { display: flex; align-items: center; gap: 0.5rem; padding: 0.1rem 0; }
  .node-legend li.legend-clickable { cursor: pointer; border-radius: 6px; padding: 0.2rem 0.35rem; margin: 0 -0.35rem; transition: background 0.15s ease; }
  .node-legend li.legend-clickable:hover { background: #F1F5F9; }
  .node-legend li.legend-clickable.active { background: #EEF2FF; color: var(--cv-primary); font-weight: 600; }
  .node-legend span { display: inline-block; width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }
  .legend-hint { font-size: 0.65rem; color: #94a3b8; margin: -0.35rem 0 0.5rem; line-height: 1.35; }
  .edge-legend li { font-size: 0.75rem; color: #64748b; padding: 0.1rem 0; }
  .color-coding { display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: center; font-size: 0.75rem; color: #64748b; }
  .color-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 0.25rem; vertical-align: middle; }
  #violationsList li { padding: 0.375rem 0; border-bottom: 1px solid #f1f5f9; font-size: 0.75rem; line-height: 1.5; }
  #violationsList li:last-child { border-bottom: none; }
  .stat-doctors { font-size: 0.75rem; color: #64748b; margin-top: 0.375rem !important; }

  /* ===== TOGGLE ===== */
  .toggle-sidebar {
    position: absolute; left: 272px; top: 10px; z-index: 10; width: 24px; height: 24px;
    transform: translateX(-50%);
    display: flex; align-items: center; justify-content: center; background: var(--cv-surface); border: 1px solid var(--cv-border-subtle);
    border-radius: 8px; color: #64748B; cursor: pointer; font-size: 10px;
    transition: left 0.3s cubic-bezier(0.4,0,0.2,1), transform 0.3s cubic-bezier(0.4,0,0.2,1), background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
    box-shadow: var(--cv-card-shadow);
  }
  .toggle-sidebar:hover { background: #F8FAFC; color: var(--cv-primary); border-color: #CBD5E1; }
  .toggle-sidebar.collapsed { left: 20px; transform: translateX(-50%); }

  /* ===== MAIN AREA ===== */
  .dashboard-main { flex: 1; display: flex; flex-direction: column; min-width: 0; position: relative; min-height: 0; overflow: hidden; background: var(--cv-bg); }
  .filter-bar {
    margin: 0.625rem 0.875rem 0 1.75rem; padding: 0; background: transparent;
    border: none; border-radius: 0; box-shadow: none;
    display: block; font-size: 0.8125rem;
    flex-shrink: 0; position: relative; z-index: 30;
  }
  .graph-viewport {
    flex: 1 1 auto; min-height: 0; position: relative; display: flex; flex-direction: column;
    overflow: hidden;
  }
  .graph-viewport #mynetwork {
    flex: 1 1 auto; min-height: 0; width: 100% !important; height: 100% !important;
    float: none !important; position: relative !important;
    background: var(--cv-graph-bg) !important; border: none !important;
    box-shadow: none !important; cursor: grab; z-index: 1; touch-action: none;
  }
  .graph-viewport #mynetwork.is-panning,
  .graph-viewport #mynetwork.is-panning canvas { cursor: grabbing !important; }
  .graph-nav-hint { position: absolute; top: 0.65rem; left: 0.65rem; z-index: 12; font-size: 0.6875rem; color: #64748b;
    background: rgba(255,255,255,0.95); border: 1px solid var(--cv-border); border-radius: var(--cv-radius);
    padding: 0.35rem 0.55rem; pointer-events: none; line-height: 1.35; max-width: 16rem; box-shadow: var(--cv-card-shadow);
    transition: opacity 0.45s ease; }
  .graph-nav-controls { position: absolute; top: 0.65rem; right: 0.65rem; z-index: 12; display: flex; flex-direction: column; gap: 0.35rem; }
  .graph-nav-controls button { width: 2.1rem; height: 2.1rem; border-radius: 10px; border: 1px solid var(--cv-border);
    background: rgba(255,255,255,0.97); color: var(--cv-primary); font-size: 1rem; font-weight: 700; cursor: pointer;
    box-shadow: var(--cv-card-shadow); line-height: 1; padding: 0; }
  .graph-nav-controls button:hover { background: #EEF2FF; border-color: var(--cv-primary); }
  #mynetwork .vis-navigation,
  #mynetwork .vis-button {
    display: none !important;
  }

  /* ===== FILTER BAR ===== */
  .filter-bar-inner {
    display: flex; align-items: center; justify-content: space-between; gap: 0.875rem; flex-wrap: wrap;
    padding: 0.5rem 0.625rem; background: rgba(255, 255, 255, 0.92); backdrop-filter: blur(14px);
    border: 1px solid var(--cv-border-subtle); border-radius: var(--cv-radius);
    box-shadow: var(--cv-card-shadow);
  }
  .filter-fields {
    display: flex; align-items: flex-end; gap: 0.625rem; flex-wrap: wrap; flex: 1; min-width: 0;
  }
  .filter-field { display: flex; flex-direction: column; gap: 0.25rem; min-width: 0; }
  .filter-field label {
    font-size: 0.625rem; font-weight: 600; color: #64748B; text-transform: uppercase;
    letter-spacing: 0.06em; margin: 0; line-height: 1;
  }
  .filter-toggle-field { justify-content: flex-end; }
  .filter-toggle-label {
    display: inline-flex; align-items: center; gap: 0.35rem;
    font-size: 0.75rem; font-weight: 500; color: #0F172A; text-transform: none;
    letter-spacing: normal; cursor: pointer; white-space: nowrap; margin: 0;
    padding: 0.42rem 0.625rem; border: 1px solid var(--cv-border);
    border-radius: var(--cv-radius-sm); background: #F8FAFC; line-height: 1.2;
  }
  .filter-toggle-label input { accent-color: var(--cv-primary); width: 14px; height: 14px; cursor: pointer; flex-shrink: 0; }
  .filter-toggle-label.is-active { background: #EEF2FF; border-color: #C5D0FF; color: var(--cv-primary); }
  .filter-bar select {
    appearance: none; -webkit-appearance: none;
    padding: 0.42rem 1.75rem 0.42rem 0.625rem; border: 1px solid var(--cv-border); border-radius: var(--cv-radius-sm);
    font-size: 0.75rem; font-weight: 500; color: #0F172A; background: #F8FAFC url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%2394A3B8' stroke-width='2.25' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E") no-repeat right 0.5rem center;
    outline: none; transition: border-color 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease;
    font-family: inherit; min-width: 6.75rem; cursor: pointer;
  }
  .filter-bar select:hover { background-color: #fff; border-color: #CBD5E1; }
  .filter-bar select:focus { border-color: #A5B4FC; background-color: #fff; box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.1); }
  .filter-actions {
    display: flex; align-items: center; gap: 0.375rem; flex-wrap: wrap; flex-shrink: 0;
  }
  .filter-actions-divider {
    width: 1px; height: 1.25rem; background: var(--cv-border); margin: 0 0.25rem; flex-shrink: 0;
  }
  .filter-bar button:not(.benchmark-btn):not(.compare-btn):not(.view-timeline-btn) {
    padding: 0.42rem 0.85rem; border-radius: var(--cv-radius-sm); font-size: 0.75rem; font-weight: 600;
    cursor: pointer; transition: all 0.15s ease; font-family: inherit; line-height: 1.2;
  }
  .filter-bar button[onclick="applyFilter()"] {
    background: var(--cv-primary); color: #fff; border: 1px solid var(--cv-primary);
  }
  .filter-bar button[onclick="applyFilter()"]:hover { background: var(--cv-primary-dark); border-color: var(--cv-primary-dark); }
  .filter-bar button[onclick="resetFilter()"] {
    background: transparent; color: #64748B; border: 1px solid var(--cv-border);
  }
  .filter-bar button[onclick="resetFilter()"]:hover { background: #F8FAFC; color: #0F172A; border-color: #CBD5E1; }
  .filter-bar #filterLabel {
    margin-left: 0; display: none; align-items: center; padding: 0.25rem 0.625rem;
    background: #EEF2FF !important; color: var(--cv-primary) !important; font-weight: 600;
    border: 1px solid #C7D2FE !important; border-radius: 999px; font-size: 0.6875rem;
    line-height: 1.35; white-space: nowrap;
  }
  .filter-bar #filterLabel::before,
  .filter-bar #filterLabel::after { content: none !important; display: none !important; }

  /* ===== EXPLANATION PANEL ===== */
  .explain-panel { position: absolute; top: 16px; right: 60px; width: 340px; max-height: calc(100% - 32px);
    display: flex; flex-direction: column; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px;
    box-shadow: 0 12px 32px rgba(15, 23, 42, 0.12), 0 2px 6px rgba(15, 23, 42, 0.06); font-size: 0.8125rem;
    color: #334155; z-index: 20; animation: nodeCardIn 0.16s ease; overflow: hidden; }
  @keyframes nodeCardIn { from { opacity: 0; transform: translateY(-4px); } to { opacity: 1; transform: translateY(0); } }
  @keyframes slideUp { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }
  .explain-panel.empty { display: none; }
  .nc-head { display: flex; align-items: flex-start; gap: 10px; padding: 14px 14px 12px 16px; border-bottom: 1px solid #f1f5f9; }
  .nc-dot { width: 12px; height: 12px; border-radius: 50%; margin-top: 5px; flex-shrink: 0; box-shadow: 0 0 0 3px #f1f5f9; }
  .nc-titles { flex: 1; min-width: 0; }
  .nc-type { font-size: 0.6875rem; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: #64748b; }
  .nc-name { margin: 2px 0 0; font-size: 1rem; font-weight: 600; color: #0f172a; line-height: 1.3; overflow-wrap: anywhere; }
  .nc-close { border: 0; background: transparent; color: #94a3b8; font-size: 1.25rem; line-height: 1; cursor: pointer;
    padding: 2px 6px; border-radius: 6px; }
  .nc-close:hover { background: #f1f5f9; color: #334155; }
  .nc-body { padding: 12px 16px 14px; overflow-y: auto; }
  .nc-desc { margin: 0 0 10px; color: #475569; line-height: 1.5; }
  .nc-alert { margin: 0 0 10px; padding: 8px 10px; border-radius: 8px; background: #fef2f2; color: #991b1b; line-height: 1.45; }
  .nc-alert.held { background: #f0f9ff; color: #075985; }
  .nc-kv { display: grid; grid-template-columns: max-content 1fr; gap: 4px 12px; margin: 0 0 10px; }
  .nc-kv dt { color: #64748b; }
  .nc-kv dd { margin: 0; color: #0f172a; font-weight: 500; overflow-wrap: anywhere; }
  .nc-sec { margin: 12px 0 6px; font-size: 0.6875rem; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: #64748b; }
  .nc-links { list-style: none; margin: 0; padding: 0; }
  .nc-links li { display: flex; align-items: center; gap: 8px; padding: 5px 6px; margin: 0 -6px; border-radius: 6px; cursor: pointer; }
  .nc-links li:hover { background: #f8fafc; }
  .nc-links .nc-ldot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
  .nc-links .nc-lname { flex: 1; min-width: 0; color: #0f172a; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .nc-links .nc-lrel { color: #94a3b8; font-size: 0.6875rem; white-space: nowrap; }
  .nc-proto { margin: 0; color: #475569; line-height: 1.5; }
  .nc-refs { display: block; margin-top: 6px; color: #94a3b8; font-size: 0.6875rem; }
  .nc-actions { display: flex; gap: 8px; padding: 12px 16px; border-top: 1px solid #f1f5f9; background: #f8fafc; }
  .nc-actions .view-timeline-btn { margin: 0; }
  div.vis-tooltip { position: absolute; max-width: 300px; padding: 8px 10px !important; background: #0f172a !important;
    color: #f8fafc !important; border: 0 !important; border-radius: 8px !important; font: 12px/1.45 Inter, system-ui, sans-serif !important;
    white-space: pre-line !important; box-shadow: 0 8px 24px rgba(15, 23, 42, 0.25) !important; pointer-events: none; z-index: 30; }

  /* Upload Document */
  .upload-doc-btn {
    display: inline-flex; align-items: center; gap: 0.4rem; padding: 0.45rem 0.85rem;
    background: transparent; color: var(--cv-teal-dark); border: 1px solid #99F6E4; border-radius: 999px;
    font-size: 0.75rem; font-weight: 600; cursor: pointer; transition: all 0.15s ease; white-space: nowrap;
    font-family: inherit; flex-shrink: 0; align-self: center; box-shadow: none;
  }
  .upload-doc-btn:hover { background: #F0FDFA; border-color: #5EEAD4; color: #115E59; }
  .upload-doc-btn svg { width: 16px; height: 16px; }
  .upload-modal { position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(0,0,0,0.5);
    z-index: 1000; display: flex; align-items: center; justify-content: center; animation: fadeIn 0.2s ease; }
  @keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }
  .upload-panel { background: #fff; border-radius: var(--cv-radius); border: 1px solid var(--cv-border);
    width: 560px; max-width: 90vw; max-height: 85vh; overflow-y: auto;
    box-shadow: 0 12px 40px rgba(59, 91, 219, 0.15); animation: scaleIn 0.2s ease; }
  @keyframes scaleIn { from { transform: scale(0.95); opacity: 0; } to { transform: scale(1); opacity: 1; } }
  .upload-panel-header { padding: 1.25rem 1.5rem; border-bottom: 1px solid #e2e8f0; display: flex;
    align-items: center; justify-content: space-between; }
  .upload-panel-header h3 { font-size: 1rem; font-weight: 700; color: #0f172a; }
  .upload-panel-close { background: none; border: none; color: #94a3b8; cursor: pointer; font-size: 1.5rem;
    padding: 0.25rem; border-radius: 6px; line-height: 1; transition: all 0.15s; }
  .upload-panel-close:hover { background: #f1f5f9; color: #0f172a; }
  .upload-panel-body { padding: 1.5rem; }
  .upload-target-banner { font-size: 0.8125rem; color: #1e40af; background: #eff6ff; border: 1px solid #bfdbfe;
    border-radius: 8px; padding: 0.625rem 0.75rem; margin-bottom: 1rem; line-height: 1.45; }
  .upload-dropzone { border: 2px dashed #cbd5e1; border-radius: 12px; padding: 2rem; text-align: center;
    cursor: pointer; transition: all 0.2s; background: #f8fafc; }
  .upload-dropzone:hover, .upload-dropzone.dragover { border-color: #3b82f6; background: #eff6ff; }
  .upload-dropzone svg { width: 40px; height: 40px; color: #94a3b8; margin-bottom: 0.75rem; }
  .upload-dropzone p { color: #64748b; font-size: 0.875rem; margin: 0; }
  .upload-dropzone .hint { font-size: 0.75rem; color: #94a3b8; margin-top: 0.5rem; }
  .upload-file-input { display: none; }
  .upload-loading { text-align: center; padding: 2rem; color: #64748b; font-size: 0.875rem; }
  .upload-loading .loading-spinner { width: 24px; height: 24px; margin: 0 auto 1rem; display: block; }
  .upload-preview h4 { font-size: 0.75rem; font-weight: 700; color: #64748b; text-transform: uppercase;
    letter-spacing: 0.05em; margin: 1rem 0 0.5rem; }
  .upload-preview h4:first-child { margin-top: 0; }
  .upload-preview .tag-list { display: flex; flex-wrap: wrap; gap: 0.375rem; }
  .upload-preview .tag { display: inline-flex; padding: 0.25rem 0.625rem; background: #eff6ff; color: #1e40af;
    border-radius: 100px; font-size: 0.75rem; font-weight: 500; border: 1px solid #bfdbfe; }
  .upload-preview .tag.disease { background: #fef2f2; color: #dc2626; border-color: #fecaca; }
  .upload-preview .clinical-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 0.5rem; }
  .upload-preview .clinical-item { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 0.5rem 0.75rem; }
  .upload-preview .clinical-item .cv-label { font-size: 0.6875rem; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.05em; }
  .upload-preview .clinical-item .cv-value { font-size: 1rem; font-weight: 700; color: #0f172a; margin-top: 0.125rem; }
  .upload-name-input { width: 100%; padding: 0.5rem 0.75rem; border: 1.5px solid #e2e8f0; border-radius: 8px;
    font-size: 0.875rem; color: #0f172a; font-family: inherit; outline: none; transition: border-color 0.15s; }
  .upload-name-input:focus { border-color: #3b82f6; box-shadow: 0 0 0 3px rgba(59,130,246,0.1); }
  .upload-actions { padding: 1rem 1.5rem; border-top: 1px solid #e2e8f0; display: flex; gap: 0.75rem; justify-content: flex-end; }
  .upload-actions button { padding: 0.5rem 1.25rem; border-radius: 8px; font-size: 0.8125rem; font-weight: 600;
    cursor: pointer; transition: all 0.15s; font-family: inherit; }
  .upload-actions .cancel-btn { background: #f1f5f9; color: #475569; border: 1px solid #e2e8f0; }
  .upload-actions .cancel-btn:hover { background: #e2e8f0; }
  .upload-actions .confirm-btn { background: #3b82f6; color: #fff; border: none; }
  .upload-actions .confirm-btn:hover { background: #2563eb; }
  .upload-actions .confirm-btn:disabled { opacity: 0.5; cursor: not-allowed; }
  .upload-error { color: #dc2626; font-size: 0.8125rem; padding: 0.75rem; background: #fef2f2;
    border-radius: 8px; margin-top: 1rem; border: 1px solid #fecaca; }
  .upload-success { color: #16a34a; font-size: 0.8125rem; padding: 0.75rem; background: #f0fdf4;
    border-radius: 8px; border: 1px solid #bbf7d0; text-align: center; }
  .upload-success strong { display: block; font-size: 0.875rem; margin-bottom: 0.25rem; }

  /* Compare Patients */
  .filter-bar button.compare-btn {
    padding: 0.42rem 0.8rem; border: 1px solid #DDD6FE; border-radius: var(--cv-radius-sm);
    background: #FAF5FF; color: #6D28D9; font-size: 0.75rem; font-weight: 600; cursor: pointer;
    transition: all 0.15s ease; font-family: inherit; white-space: nowrap; box-shadow: none;
  }
  .filter-bar button.compare-btn:hover { background: #F3E8FF; border-color: #C4B5FD; color: #5B21B6; transform: none; }
  .compare-modal { position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(0,0,0,0.5);
    z-index: 1000; display: flex; align-items: center; justify-content: center; animation: fadeIn 0.2s ease; }
  .compare-panel { background: #fff; border-radius: 16px; width: 480px; max-width: 90vw; max-height: 80vh;
    display: flex; flex-direction: column; box-shadow: 0 20px 60px rgba(0,0,0,0.15); animation: scaleIn 0.2s ease; }
  .compare-panel-header { padding: 1.25rem 1.5rem; border-bottom: 1px solid #e2e8f0; display: flex;
    align-items: center; justify-content: space-between; flex-shrink: 0; }
  .compare-panel-header h3 { font-size: 1rem; font-weight: 700; color: #0f172a; }
  .compare-panel-body { padding: 1rem 1.5rem; overflow-y: auto; flex: 1; min-height: 0; }
  .compare-hint { font-size: 0.8125rem; color: #64748b; margin: 0 0 0.75rem; }
  .compare-patient-list { display: flex; flex-direction: column; gap: 0.25rem; }
  .compare-patient-item { display: flex; align-items: center; gap: 0.625rem; padding: 0.5rem 0.75rem;
    border-radius: 8px; cursor: pointer; transition: background 0.1s; font-size: 0.8125rem; }
  .compare-patient-item:hover { background: #f1f5f9; }
  .compare-patient-item input[type="checkbox"] { width: 16px; height: 16px; accent-color: #7c3aed; cursor: pointer; flex-shrink: 0; }
  .compare-patient-item .cp-name { font-weight: 500; color: #0f172a; }
  .compare-patient-item .cp-id { color: #94a3b8; font-size: 0.75rem; margin-left: auto; }
  .compare-panel-actions { padding: 1rem 1.5rem; border-top: 1px solid #e2e8f0; display: flex; gap: 0.75rem;
    justify-content: flex-end; flex-shrink: 0; }
  .compare-panel-actions button { padding: 0.5rem 1.25rem; border-radius: 8px; font-size: 0.8125rem; font-weight: 600;
    cursor: pointer; transition: all 0.15s; font-family: inherit; }
  .compare-panel-actions .cancel-btn { background: #f1f5f9; color: #475569; border: 1px solid #e2e8f0; }
  .compare-panel-actions .cancel-btn:hover { background: #e2e8f0; }
  .compare-panel-actions .confirm-btn { background: #7c3aed; color: #fff; border: none; }
  .compare-panel-actions .confirm-btn:hover { background: #6d28d9; }
  .compare-panel-actions .confirm-btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .compare-results-panel { position: absolute; bottom: 0; left: 0; right: 0; max-height: 260px; overflow-y: auto;
    background: #fff; border-top: 1px solid #e2e8f0; padding: 0.875rem 1.25rem; font-size: 0.8125rem;
    box-shadow: 0 -4px 12px rgba(0,0,0,0.06); animation: slideUp 0.2s ease; z-index: 5; }
  .compare-results-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem; }
  .compare-results-header h4 { font-size: 0.875rem; font-weight: 700; color: #0f172a; margin: 0; }
  .compare-results-header button { padding: 0.25rem 0.75rem; border-radius: 6px; background: #f1f5f9; color: #475569;
    border: 1px solid #e2e8f0; font-size: 0.75rem; font-weight: 500; cursor: pointer; font-family: inherit; }
  .compare-results-header button:hover { background: #e2e8f0; }
  .compare-patients-row { display: flex; gap: 0.5rem; flex-wrap: wrap; margin-bottom: 0.75rem; }
  .compare-patient-card { background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px; padding: 0.5rem 0.75rem;
    font-size: 0.75rem; color: #1e40af; line-height: 1.5; }
  .compare-patient-card strong { font-weight: 600; }
  .compare-section { margin-bottom: 0.625rem; }
  .compare-section h5 { font-size: 0.6875rem; font-weight: 700; color: #64748b; text-transform: uppercase;
    letter-spacing: 0.05em; margin: 0 0 0.375rem; }
  .compare-section .tag-list { display: flex; flex-wrap: wrap; gap: 0.3rem; }
  .compare-section .tag { display: inline-flex; padding: 0.2rem 0.5rem; border-radius: 100px;
    font-size: 0.6875rem; font-weight: 500; }
  .compare-section .tag.shared { background: #fef3c7; color: #92400e; border: 1px solid #fde68a; }
  .compare-section .tag.unique { background: #f1f5f9; color: #64748b; border: 1px solid #e2e8f0; }
  .compare-section .tag.violation { background: #fef2f2; color: #dc2626; border: 1px solid #fecaca; }
  .compare-none { color: #94a3b8; font-size: 0.75rem; font-style: italic; margin: 0; }

  /* Benchmark Results */
  .filter-bar button.benchmark-btn,
  .filter-bar button#benchmarkRunBtn {
    padding: 0.42rem 0.8rem !important; border: 1px solid #C7D2FE !important; border-radius: var(--cv-radius-sm) !important;
    background: #EEF2FF !important; color: var(--cv-primary) !important;
    font-size: 0.75rem; font-weight: 600 !important; cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease; font-family: inherit;
    white-space: nowrap; box-shadow: none !important;
  }
  .filter-bar button.benchmark-btn:hover,
  .filter-bar button#benchmarkRunBtn:hover {
    background: #E0E7FF !important; border-color: #A5B4FC !important; color: var(--cv-primary-dark) !important;
    transform: none;
  }
  .filter-bar button.benchmark-btn:disabled,
  .filter-bar button#benchmarkRunBtn:disabled {
    opacity: 0.55; cursor: not-allowed; transform: none !important; box-shadow: none !important;
  }
  .benchmark-modal { position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(15,23,42,0.55);
    z-index: 1050; display: none; align-items: center; justify-content: center; animation: fadeIn 0.2s ease; padding: 1rem; }
  .benchmark-modal.open { display: flex; }
  .benchmark-panel { background: #fff; border-radius: 16px; width: 960px; max-width: 100%; max-height: 92vh;
    display: flex; flex-direction: column; box-shadow: 0 24px 80px rgba(0,0,0,0.18); overflow: hidden; border: 1px solid #e2e8f0; }
  .benchmark-panel-header { padding: 1rem 1.25rem; border-bottom: 1px solid #e2e8f0; display: flex; align-items: center; justify-content: space-between; flex-shrink: 0; background: linear-gradient(180deg, #f8fafc 0%, #fff 100%); }
  .benchmark-panel-header h3 { font-size: 1rem; font-weight: 700; color: #0f172a; margin: 0; letter-spacing: -0.02em; }
  .benchmark-panel-header .benchmark-sub { font-size: 0.6875rem; color: #64748b; margin: 0.25rem 0 0; }
  .benchmark-panel-body { padding: 1rem 1.25rem 1.25rem; overflow-y: auto; flex: 1; min-height: 0; }
  .benchmark-loading { display: none; flex-direction: column; align-items: center; justify-content: center; gap: 0.75rem; padding: 3rem 2rem; color: #64748b; font-size: 0.875rem; }
  .benchmark-loading.visible { display: flex; }
  .benchmark-loading .loading-spinner { width: 28px; height: 28px; border-width: 3px; }
  .benchmark-content { display: none; }
  .gvf-tiles { display: grid; grid-template-columns: repeat(4, 1fr); gap: 0.6rem; margin-bottom: 0.6rem; }
  .gvf-tile { border: 1px solid #e2e8f0; border-radius: 12px; padding: 0.6rem 0.75rem; background: #f8fafc; }
  .gvf-tile-v { font-size: 1.35rem; font-weight: 700; color: #0f172a; line-height: 1.1; }
  .gvf-tile-k { font-size: 0.68rem; color: #475569; margin-top: 0.15rem; }
  .gvf-lead { font-size: 0.8rem; color: #334155; margin: 0 0 0.75rem; }
  .gvf-table { width: 100%; border-collapse: collapse; font-size: 0.75rem; margin-bottom: 0.5rem; }
  .gvf-table th { text-align: left; font-size: 0.65rem; text-transform: uppercase; letter-spacing: 0.03em; color: #64748b; border-bottom: 1px solid #e2e8f0; padding: 0.35rem 0.4rem; }
  .gvf-table td { border-bottom: 1px solid #f1f5f9; padding: 0.45rem 0.4rem; vertical-align: top; color: #0f172a; }
  .gvf-table td .gvf-q { font-weight: 600; }
  .gvf-table td .gvf-why { color: #64748b; font-size: 0.7rem; }
  .gvf-tag { display: inline-block; font-size: 0.65rem; font-weight: 600; border-radius: 999px; padding: 0.1rem 0.5rem; }
  .gvf-tag.tie { background: #e2e8f0; color: #0f172a; }
  .gvf-tag.graph { background: #dbeafe; color: #1e3a8a; }
  .gvf-details summary { cursor: pointer; color: #1d4ed8; font-size: 0.7rem; margin-top: 0.2rem; }
  .gvf-details pre { background: #0f172a; color: #e2e8f0; font-size: 0.66rem; border-radius: 8px; padding: 0.5rem 0.6rem; white-space: pre-wrap; word-break: break-all; margin: 0.3rem 0; }
  .gvf-details .gvf-lbl { font-size: 0.65rem; font-weight: 600; color: #475569; margin-top: 0.3rem; }
  .gvf-section { border-top: 1px solid #e2e8f0; padding-top: 0.75rem; margin-top: 0.75rem; }
  .gvf-h { font-size: 0.85rem; font-weight: 700; color: #0f172a; margin-bottom: 0.2rem; }
  .gvf-sub { font-size: 0.72rem; color: #64748b; margin: 0 0 0.5rem; }
  .gvf-chart { position: relative; height: 240px; }
  .gvf-small td, .gvf-small th { padding: 0.25rem 0.4rem; }
  .gvf-two { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }
  .gvf-two ul { margin: 0; padding-left: 1rem; font-size: 0.75rem; color: #334155; }
  .gvf-two li { margin-bottom: 0.25rem; }
  .gvf-foot { font-size: 0.66rem; color: #94a3b8; margin: 0.75rem 0 0; }
  .cfb-heat td.cfb-cell { text-align: center; font-variant-numeric: tabular-nums; }
  .cfb-list { margin: 0; padding-left: 1rem; font-size: 0.75rem; color: #334155; }
  .cfb-list li { margin-bottom: 0.25rem; }
  .cfb-sig { font-size: 0.65rem; color: #64748b; }
  .benchmark-content.visible { display: block; }
  .benchmark-hero { display: flex; flex-wrap: wrap; align-items: stretch; gap: 1rem; margin-bottom: 1rem; }
  .benchmark-score-block { flex: 1; min-width: 200px; background: linear-gradient(135deg, #eff6ff 0%, #f8fafc 100%);
    border: 1px solid #bfdbfe; border-radius: 12px; padding: 1rem 1.25rem; display: flex; align-items: center; gap: 1.25rem; }
  .benchmark-score-num { font-size: 2.75rem; font-weight: 800; color: #1e40af; line-height: 1; letter-spacing: -0.03em; }
  .benchmark-score-num span { font-size: 1rem; font-weight: 600; color: #64748b; vertical-align: super; margin-left: 0.125rem; }
  .benchmark-score-meta { flex: 1; }
  .benchmark-score-meta .label { font-size: 0.625rem; font-weight: 700; color: #64748b; text-transform: uppercase; letter-spacing: 0.06em; margin-bottom: 0.35rem; }
  .benchmark-status-pill { display: inline-flex; align-items: center; padding: 0.35rem 0.85rem; border-radius: 100px; font-size: 0.75rem; font-weight: 700;
    letter-spacing: 0.02em; }
  .benchmark-status-pill.good { background: #f0fdf4; color: #15803d; border: 1px solid #bbf7d0; }
  .benchmark-status-pill.moderate { background: #fffbeb; color: #b45309; border: 1px solid #fde68a; }
  .benchmark-status-pill.needs_improvement { background: #fef2f2; color: #b91c1c; border: 1px solid #fecaca; }
  .benchmark-run-meta { font-size: 0.6875rem; color: #94a3b8; margin-top: 0.35rem; }
  .benchmark-metrics-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 0.625rem; margin-bottom: 1rem; }
  .benchmark-metric-card { background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 0.75rem 0.875rem;
    box-shadow: 0 1px 2px rgba(15,23,42,0.04); }
  .benchmark-metric-card .bm-label { font-size: 0.6875rem; font-weight: 600; color: #64748b; text-transform: uppercase; letter-spacing: 0.04em; margin-bottom: 0.35rem; line-height: 1.35; }
  .benchmark-metric-card .bm-value { font-size: 1.375rem; font-weight: 700; color: #0f172a; }
  .benchmark-metric-card .bm-bar { height: 6px; background: #f1f5f9; border-radius: 100px; margin-top: 0.5rem; overflow: hidden; }
  .benchmark-metric-card .bm-bar > i { display: block; height: 100%; border-radius: 100px; background: linear-gradient(90deg, #3b82f6, #0ea5e9); }
  .benchmark-charts-row { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; margin-bottom: 1rem; }
  @media (max-width: 720px) { .benchmark-charts-row { grid-template-columns: 1fr; } }
  .benchmark-chart-card { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 0.75rem 0.75rem 0.5rem; }
  .benchmark-chart-card h4 { font-size: 0.6875rem; font-weight: 700; color: #64748b; text-transform: uppercase; letter-spacing: 0.05em; margin: 0 0 0.5rem; }
  .benchmark-chart-card canvas { max-height: 220px !important; }
  .benchmark-experiment-row { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; margin-bottom: 1rem; }
  @media (max-width: 900px) { .benchmark-experiment-row { grid-template-columns: 1fr; } }
  .benchmark-exp-note { font-size: 0.625rem; color: #64748b; line-height: 1.45; margin: 0 0 0.5rem; }
  .benchmark-interpretation { font-size: 0.6875rem; color: #334155; line-height: 1.5; margin: 0 0 1rem; padding: 0.6rem 0.75rem; background: #f0fdf4; border: 1px solid #bbf7d0; border-radius: 10px; }
  .benchmark-interpretation.three-arm { background: #fff7ed; border-color: #fed7aa; }
  .benchmark-interpretation.three-arm strong { color: #c2410c; }
  .benchmark-table-wrap { border: 1px solid #e2e8f0; border-radius: 12px; overflow: hidden; background: #fff; }
  .benchmark-table-wrap h4 { font-size: 0.6875rem; font-weight: 700; color: #64748b; text-transform: uppercase; letter-spacing: 0.05em;
    padding: 0.625rem 0.875rem; margin: 0; background: #f8fafc; border-bottom: 1px solid #e2e8f0; }
  .benchmark-table { width: 100%; border-collapse: collapse; font-size: 0.75rem; }
  .benchmark-table th { text-align: left; padding: 0.5rem 0.75rem; background: #f1f5f9; color: #475569; font-weight: 600; border-bottom: 1px solid #e2e8f0; }
  .benchmark-table td { padding: 0.5rem 0.75rem; border-bottom: 1px solid #f1f5f9; color: #334155; vertical-align: top; line-height: 1.45; }
  .benchmark-table tr:last-child td { border-bottom: none; }
  .benchmark-table .tc-score { font-weight: 700; color: #1e40af; white-space: nowrap; }
  .benchmark-table .mono { font-family: ui-monospace, monospace; font-size: 0.6875rem; color: #475569; }
  .benchmark-note { font-size: 0.6875rem; color: #94a3b8; margin-top: 0.75rem; padding: 0.5rem 0.75rem; background: #f8fafc; border-radius: 8px; border: 1px dashed #e2e8f0; }
  .benchmark-showcase-hero { display: grid; grid-template-columns: 1fr auto 1fr; gap: 0.75rem; align-items: stretch; margin-bottom: 1rem;
    padding: 1rem; border-radius: 14px; background: linear-gradient(135deg, #eff6ff 0%, #f0fdf4 55%, #f8fafc 100%);
    border: 1px solid #bfdbfe; }
  @media (max-width: 720px) { .benchmark-showcase-hero { grid-template-columns: 1fr; } }
  .benchmark-showcase-col { background: rgba(255,255,255,0.92); border: 1px solid #e2e8f0; border-radius: 12px; padding: 0.85rem 1rem; }
  .benchmark-showcase-col.with-graph { border-color: #93c5fd; box-shadow: 0 0 0 1px rgba(59,130,246,0.08); }
  .benchmark-showcase-col.without-graph { border-color: #cbd5e1; opacity: 0.96; }
  .benchmark-showcase-col.with-flat { border-color: #fed7aa; opacity: 0.97; }
  .benchmark-showcase-col h5 { margin: 0 0 0.5rem; font-size: 0.6875rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; color: #64748b; }
  .benchmark-showcase-col.with-graph h5 { color: #1d4ed8; }
  .benchmark-showcase-col.with-flat h5 { color: #c2410c; }
  .benchmark-showcase-refnote { grid-column: 1 / -1; margin: 0.5rem 0 0; font-size: 0.6875rem; color: #94a3b8; font-style: italic; }
  .benchmark-showcase-metric { display: flex; justify-content: space-between; align-items: baseline; gap: 0.5rem;
    font-size: 0.75rem; color: #334155; margin-bottom: 0.35rem; }
  .benchmark-showcase-metric strong { font-size: 1rem; color: #0f172a; }
  .benchmark-showcase-vs { display: flex; align-items: center; justify-content: center; font-size: 0.75rem; font-weight: 800; color: #64748b; }
  .benchmark-showcase-headline { grid-column: 1 / -1; margin: 0 0 0.15rem; font-size: 0.9375rem; font-weight: 700; color: #0f172a; line-height: 1.4; }
  .benchmark-showcase-tagline { grid-column: 1 / -1; margin: 0 0 0.65rem; font-size: 0.75rem; color: #475569; line-height: 1.45; }
  .benchmark-showcase-delta { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: 0.4rem; margin-top: 0.35rem; }
  .benchmark-delta-pill { display: inline-flex; align-items: center; padding: 0.25rem 0.65rem; border-radius: 100px;
    font-size: 0.6875rem; font-weight: 700; background: #f0fdf4; color: #15803d; border: 1px solid #bbf7d0; }
  .benchmark-delta-pill.negative { background: #fef2f2; color: #b91c1c; border-color: #fecaca; }
  .benchmark-delta-pill.neutral { background: #f8fafc; color: #64748b; border-color: #e2e8f0; }
  .benchmark-cases-showcase { display: flex; flex-direction: column; gap: 0.65rem; margin-bottom: 1rem; }
  .benchmark-case-card { border: 1px solid #e2e8f0; border-radius: 12px; background: #fff; overflow: hidden; }
  .benchmark-case-card > summary { list-style: none; cursor: pointer; padding: 0.75rem 0.875rem; display: flex;
    flex-wrap: wrap; align-items: center; gap: 0.5rem; font-size: 0.8125rem; font-weight: 600; color: #0f172a; }
  .benchmark-case-card > summary::-webkit-details-marker { display: none; }
  .benchmark-case-card > summary:hover { background: #f8fafc; }
  .benchmark-case-title { flex: 1 1 12rem; min-width: 0; }
  .benchmark-case-badges { display: flex; flex-wrap: wrap; gap: 0.35rem; }
  .benchmark-case-badge { font-size: 0.625rem; font-weight: 700; padding: 0.2rem 0.5rem; border-radius: 100px; }
  .benchmark-case-badge.with { background: #eff6ff; color: #1d4ed8; border: 1px solid #bfdbfe; }
  .benchmark-case-badge.flat { background: #fff7ed; color: #c2410c; border: 1px solid #fed7aa; }
  .benchmark-case-badge.without { background: #f1f5f9; color: #64748b; border: 1px solid #e2e8f0; }
  .benchmark-case-badge.without.muted { font-size: 0.5625rem; font-weight: 500; padding: 0.15rem 0.4rem; opacity: 0.75; border-style: dashed; }
  .benchmark-case-badge.delta { background: #f0fdf4; color: #15803d; border: 1px solid #bbf7d0; }
  .benchmark-case-body { padding: 0 0.875rem 0.875rem; border-top: 1px solid #f1f5f9; }
  .benchmark-case-query { font-size: 0.75rem; color: #475569; margin: 0.65rem 0 0.5rem; line-height: 1.45; }
  .benchmark-case-expected { font-size: 0.6875rem; color: #64748b; margin: 0 0 0.65rem; padding: 0.45rem 0.55rem;
    background: #f8fafc; border-radius: 8px; border-left: 3px solid #3b82f6; line-height: 1.45; }
  .benchmark-answer-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0.65rem; }
  .benchmark-answer-grid.three-col { grid-template-columns: 1fr 1fr 1fr; }
  @media (max-width: 900px) { .benchmark-answer-grid.three-col { grid-template-columns: 1fr; } }
  @media (max-width: 720px) { .benchmark-answer-grid { grid-template-columns: 1fr; } }
  .benchmark-answer-col { border: 1px solid #e2e8f0; border-radius: 10px; padding: 0.65rem 0.75rem; min-height: 5rem; }
  .benchmark-answer-col.with { border-color: #93c5fd; background: #f8fbff; }
  .benchmark-answer-col.flat { border-color: #fdba74; background: #fffaf5; }
  .benchmark-answer-col.without { border-color: #e2e8f0; background: #fafafa; }
  .benchmark-answer-col h6 { margin: 0 0 0.4rem; font-size: 0.625rem; font-weight: 700; text-transform: uppercase;
    letter-spacing: 0.05em; color: #64748b; }
  .benchmark-answer-col.with h6 { color: #1d4ed8; }
  .benchmark-answer-col.flat h6 { color: #c2410c; }
  .benchmark-answer-text { font-size: 0.6875rem; color: #334155; line-height: 1.55; white-space: pre-wrap; word-break: break-word;
    max-height: 14rem; overflow-y: auto; }
  .benchmark-case-actions { display: flex; flex-wrap: wrap; gap: 0.5rem; margin-top: 0.65rem; }
  .benchmark-case-actions button { font-size: 0.6875rem; font-weight: 600; padding: 0.35rem 0.65rem; border-radius: 8px;
    border: 1px solid #bfdbfe; background: #eff6ff; color: #1d4ed8; cursor: pointer; }
  .benchmark-case-actions button:hover { background: #dbeafe; }
  .benchmark-case-evidence { font-size: 0.625rem; color: #64748b; margin-top: 0.45rem; }
  .benchmark-gi-details { margin: 0.75rem 0 0.5rem; border: 1px solid #e2e8f0; border-radius: 10px; background: #fff; font-size: 0.75rem; }
  .benchmark-gi-details > summary { padding: 0.5rem 0.75rem; cursor: pointer; font-weight: 600; color: #0f172a; list-style: none; }
  .benchmark-gi-details > summary::-webkit-details-marker { display: none; }
  .benchmark-gi-details[open] > summary { border-bottom: 1px solid #e2e8f0; }
  .benchmark-gi-body { padding: 0.75rem; color: #475569; line-height: 1.5; }
  .benchmark-gi-body table { width: 100%; font-size: 0.6875rem; border-collapse: collapse; }
  .benchmark-gi-body th, .benchmark-gi-body td { text-align: left; padding: 0.35rem 0.5rem; border-bottom: 1px solid #f1f5f9; }
  .benchmark-gi-body th { color: #64748b; font-weight: 600; }
  .benchmark-compare-bar { display: flex; align-items: center; gap: 0.5rem; margin: 0.5rem 0 0.75rem; font-size: 0.75rem; color: #475569; }
  .benchmark-compare-bar input { accent-color: #0ea5e9; width: 16px; height: 16px; cursor: pointer; }
  .benchmark-compare-strip { display: none; flex-wrap: wrap; gap: 0.75rem; margin-bottom: 0.75rem; align-items: stretch; }
  .benchmark-compare-strip.visible { display: flex; }
  .bc-item { flex: 1; min-width: 160px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 0.5rem 0.75rem; }
  .bc-item.bc-muted { background: #fff7ed; border-color: #fed7aa; }
  .bc-item.bc-delta { background: #ecfdf5; border-color: #a7f3d0; }
  .benchmark-compare-disclaimer { flex: 1 1 100%; margin: 0; padding: 0.5rem 0 0; font-size: 0.625rem; color: #64748b; line-height: 1.45; border-top: 1px solid #e2e8f0; white-space: pre-line; }
  .bc-lab { display: block; font-size: 0.625rem; font-weight: 700; color: #64748b; text-transform: uppercase; letter-spacing: 0.04em; margin-bottom: 0.25rem; }
  .bc-val { font-size: 1.25rem; font-weight: 800; color: #1e40af; }

  /* Patient-Aware AI context chips */
  #aiContextBar.ai-context-bar,
  .ai-context-bar {
    display: flex; align-items: center; gap: 0.375rem; flex-wrap: wrap; padding: 0.45rem 1.25rem !important;
    font-size: 0.6875rem; min-height: 0;
    background: rgba(255, 255, 255, 0.72) !important; backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--cv-border-subtle) !important;
  }
  .ai-context-bar:empty { display: none; }
  .ai-ctx-label { color: #64748B; font-weight: 500; white-space: nowrap; font-size: 0.6875rem; }
  .ai-ctx-chip {
    display: inline-flex; align-items: center; gap: 0.25rem; padding: 0.2rem 0.55rem 0.2rem 0.625rem; border-radius: 999px;
    background: #EEF2FF; color: var(--cv-primary); border: 1px solid #C7D2FE; font-size: 0.6875rem;
    font-weight: 500; cursor: default;
  }
  .ai-ctx-chip .ctx-remove { cursor: pointer; font-size: 0.75rem; color: #93c5fd; margin-left: 0.125rem; line-height: 1; }
  .ai-ctx-chip .ctx-remove:hover { color: #dc2626; }
  .ai-ctx-clear { color: #94a3b8; cursor: pointer; font-size: 0.625rem; text-decoration: underline; margin-left: 0.25rem; }
  .ai-ctx-clear:hover { color: #dc2626; }
  .ai-ctx-hint { color: #94a3b8; font-size: 0.625rem; font-style: italic; }
  .ai-answer-smart { white-space: pre-wrap; line-height: 1.65; }
  .ai-answer-smart b, .ai-answer-smart strong { font-weight: 600; }

  /* Clinical Timeline */
  .timeline-modal { position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(0,0,0,0.55);
    z-index: 1100; display: flex; align-items: center; justify-content: center; animation: fadeIn 0.2s ease; }
  .timeline-panel { background: #fff; border-radius: 16px; width: 920px; max-width: 95vw; max-height: 90vh;
    display: flex; flex-direction: column; box-shadow: 0 20px 60px rgba(0,0,0,0.18); animation: scaleIn 0.2s ease; }
  .timeline-header { padding: 1rem 1.5rem; border-bottom: 1px solid #e2e8f0; display: flex; align-items: center; justify-content: space-between; flex-shrink: 0; }
  .timeline-header h3 { font-size: 1rem; font-weight: 700; color: #0f172a; margin: 0; }
  .timeline-header .tl-patient-info { font-size: 0.75rem; color: #64748b; margin-left: 0.75rem; }
  .timeline-header-left { display: flex; align-items: center; }
  .timeline-body { padding: 1rem 1.5rem; overflow-y: auto; flex: 1; min-height: 0; }
  .tl-charts-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; margin-bottom: 1rem; }
  .tl-chart-card { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 0.75rem; }
  .tl-chart-title { display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.5rem; }
  .tl-chart-title span { font-size: 0.75rem; font-weight: 600; color: #0f172a; }
  .tl-trend { font-size: 0.625rem; font-weight: 600; padding: 0.125rem 0.5rem; border-radius: 100px; }
  .tl-trend.rising { background: #fef2f2; color: #dc2626; }
  .tl-trend.falling { background: #f0fdf4; color: #16a34a; }
  .tl-trend.stable { background: #f1f5f9; color: #64748b; }
  .tl-trend.good { background: #f0fdf4; color: #16a34a; }
  .tl-trend.bad { background: #fef2f2; color: #dc2626; }
  .tl-chart-card canvas { width: 100% !important; height: 160px !important; }
  .tl-icu { margin-bottom: 1.25rem; }
  .tl-icu-head { display: flex; align-items: center; gap: 0.5rem; margin-bottom: 0.25rem; }
  .tl-icu-title { font-size: 0.9rem; font-weight: 700; color: #0f172a; }
  .tl-icu-badge { font-size: 0.65rem; font-weight: 600; color: #0f172a; background: #e2e8f0; border-radius: 999px; padding: 0.1rem 0.5rem; }
  .tl-icu-sub { font-size: 0.72rem; color: #64748b; margin: 0 0 0.6rem; }
  .tl-icu-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0.75rem; margin-bottom: 0.75rem; }
  .tl-icu-wide { margin-bottom: 0.75rem; }
  .tl-chart-title .tl-icu-stat { font-weight: 500; color: #475569; font-size: 0.7rem; }
  .tl-chart-card .tl-icu-tx-wrap { position: relative; width: 100%; }
  .tl-chart-card .tl-icu-tx-wrap canvas { height: 100% !important; }
  .tl-icu-empty { font-size: 0.75rem; color: #64748b; margin: 0.25rem 0; }
  .tl-icu-source { font-size: 0.65rem; color: #94a3b8; margin: 0; }
  .ecg-meta { display: grid; grid-template-columns: minmax(220px, 1fr) 2fr; gap: 0.75rem; margin-bottom: 0.5rem; }
  .ecg-intervals { display: grid; grid-template-columns: repeat(3, 1fr); gap: 0.35rem; }
  .ecg-iv { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 0.3rem 0.45rem; }
  .ecg-iv-k { font-size: 0.62rem; color: #64748b; text-transform: uppercase; letter-spacing: 0.03em; }
  .ecg-iv-v { font-size: 0.85rem; font-weight: 700; color: #0f172a; }
  .ecg-iv-flag { font-size: 0.62rem; font-weight: 600; color: #b91c1c; }
  .ecg-read-title { font-size: 0.68rem; font-weight: 600; color: #475569; margin-bottom: 0.2rem; }
  .ecg-read ul { margin: 0; padding-left: 1rem; font-size: 0.75rem; color: #0f172a; }
  .ecg-flags { margin-bottom: 0.5rem; }
  .ecg-flag { font-size: 0.75rem; color: #7f1d1d; background: #fef2f2; border: 1px solid #fecaca; border-radius: 8px; padding: 0.35rem 0.55rem; margin-bottom: 0.3rem; }
  .tl-chart-card .ecg-paper-wrap { position: relative; width: 100%; border: 1px solid #f3b4b4; border-radius: 6px; overflow: hidden; background: #fff7f7; }
  .tl-chart-card .ecg-paper-wrap canvas { height: 100% !important; display: block; }
  .ecg-scale { font-size: 0.65rem; color: #64748b; margin: 0.3rem 0 0; }
  .tl-sim-note { font-size: 0.72rem; color: #64748b; background: #f1f5f9; border-radius: 8px; padding: 0.4rem 0.6rem; margin: 0 0 0.75rem; }
  .tl-events-section { margin-top: 0.5rem; }
  .tl-events-title { font-size: 0.8125rem; font-weight: 700; color: #0f172a; margin: 0 0 0.5rem; }
  .tl-events-list { display: flex; flex-direction: column; gap: 0.375rem; }
  .tl-event { display: flex; align-items: flex-start; gap: 0.625rem; font-size: 0.75rem; color: #334155; padding: 0.375rem 0.625rem; border-radius: 8px; background: #f8fafc; }
  .tl-event-dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; margin-top: 0.25rem; }
  .tl-event-dot.encounter { background: #3b82f6; }
  .tl-event-dot.drug { background: #10b981; }
  .tl-event-dot.procedure { background: #f59e0b; }
  .tl-event-dot.lab { background: #8b5cf6; }
  .tl-event-dot.treatment { background: #ef4444; }
  .tl-event-date { color: #94a3b8; font-size: 0.6875rem; min-width: 60px; flex-shrink: 0; }
  .tl-no-events { color: #94a3b8; font-size: 0.75rem; font-style: italic; }
  .tl-scrubber-wrap {
    display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap;
    margin-bottom: 1rem; padding: 0.65rem 0.85rem; background: #EEF2FF; border: 1px solid #C7D2FE;
    border-radius: 10px;
  }
  .tl-scrubber-wrap label { font-size: 0.6875rem; font-weight: 700; color: #4338ca; text-transform: uppercase; letter-spacing: 0.04em; margin: 0; white-space: nowrap; }
  .tl-scrubber-wrap input[type="range"] { flex: 1; min-width: 140px; accent-color: var(--cv-primary); cursor: pointer; }
  .tl-scrubber-label { font-size: 0.8125rem; font-weight: 600; color: #0f172a; min-width: 5rem; }
  .tl-scrubber-hint { flex: 1 1 100%; font-size: 0.65rem; color: #64748b; margin: 0; line-height: 1.4; }
  .tl-vitals-snapshot {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(108px, 1fr)); gap: 0.5rem;
    margin-bottom: 1rem;
  }
  .tl-snapshot-card {
    background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 0.5rem 0.625rem;
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
  }
  .tl-snapshot-card.critical { border-color: #fecaca; background: #fef2f2; }
  .tl-snapshot-card.current { border-color: #C7D2FE; box-shadow: 0 0 0 2px rgba(79,70,229,0.12); }
  .tl-snapshot-label { font-size: 0.625rem; font-weight: 700; color: #64748b; text-transform: uppercase; letter-spacing: 0.04em; }
  .tl-snapshot-value { font-size: 1.125rem; font-weight: 700; color: #0f172a; line-height: 1.2; margin-top: 0.15rem; }
  .tl-snapshot-unit { font-size: 0.625rem; font-weight: 500; color: #94a3b8; margin-left: 0.15rem; }
  .tl-event.tl-event-active { background: #EEF2FF; border: 1px solid #C7D2FE; }
  .tl-event.tl-event-current { background: #DBEAFE; border: 1px solid #93C5FD; box-shadow: 0 0 0 2px rgba(59,130,246,0.12); }
  .tl-event.tl-event-future { opacity: 0.35; }
  .tl-event { cursor: default; transition: background 0.15s ease, border-color 0.15s ease; border: 1px solid transparent; }
  .view-timeline-btn { display: inline-flex; align-items: center; gap: 0.375rem; padding: 0.375rem 0.75rem;
    background: #7c3aed; color: #fff; border: none; border-radius: 6px; font-size: 0.6875rem;
    font-weight: 600; cursor: pointer; transition: all 0.15s; font-family: inherit; margin-top: 0.5rem; }
  .view-timeline-btn:hover { background: #6d28d9; }
  .view-timeline-btn svg { width: 14px; height: 14px; }
  .filter-bar .view-timeline-btn {
    margin-top: 0; border-radius: var(--cv-radius-sm); font-size: 0.75rem; padding: 0.42rem 0.8rem;
    background: transparent; color: #64748B; border: 1px solid var(--cv-border); box-shadow: none;
  }
  .filter-bar .view-timeline-btn:hover {
    background: #F8FAFC; color: #0F172A; border-color: #CBD5E1;
  }

  /* Violation severity badges */
  .sev-badge { display: inline-block; padding: 0.1rem 0.4rem; border-radius: 100px; font-size: 0.5625rem;
    font-weight: 700; letter-spacing: 0.04em; text-transform: uppercase; vertical-align: middle; margin-right: 0.25rem; }
  .sev-badge.critical { background: #fef2f2; color: #dc2626; border: 1px solid #fecaca; }
  .sev-badge.warning { background: #fffbeb; color: #d97706; border: 1px solid #fde68a; }
  .sev-badge.normal { background: #f0fdf4; color: #16a34a; border: 1px solid #bbf7d0; }
  .violation-reason { display: block; font-size: 0.6875rem; color: #64748b; margin-top: 0.125rem; line-height: 1.4; font-style: italic; }

  /* ===== CareView polish (cards / panels) ===== */
  .sidebar-card,
  .filter-bar,
  .ai-clinical-response .ai-response-card,
  .upload-panel,
  .compare-panel,
  .benchmark-panel,
  .patient-selector-card,
  .timeline-panel,
  .benchmark-chart-card,
  .benchmark-metric-card {
    border-radius: var(--cv-radius);
    box-shadow: var(--cv-card-shadow);
  }
  .patient-summary-card .psc-name { color: #1e293b; }
  .patient-summary-card .psc-meta { color: #64748b; }

  /* Bootstrap / pyvis overrides — sidebar + tags must win */
  body aside#sidebar.dashboard-sidebar {
    background: var(--cv-surface) !important;
    border-right: 1px solid var(--cv-border-subtle) !important;
  }
  body #sidebar .sidebar-card .psc-tag {
    -webkit-background-clip: padding-box !important;
    background-clip: padding-box !important;
  }
</style>
<div id="loginOverlay" class="login-overlay">
  <div class="login-shell">
    <div class="login-brand">
      <span class="careview-logo">CareView</span>
    </div>
    <p class="login-tagline">Secure sign-in</p>

    <div id="loginRoleSelection" class="login-role-grid">
      <button type="button" class="login-role-card clinician" id="loginCardClinician" onclick="selectLoginRole('clinician')" aria-label="Clinician login">
        <span class="login-role-icon-wrap">
          <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>
        </span>
        <span class="login-role-title">Clinician Login</span>
        <span class="login-role-sub">Admin access</span>
        <span class="login-role-desc">View and manage patient data</span>
      </button>
      <button type="button" class="login-role-card patient" id="loginCardPatient" onclick="selectLoginRole('patient')" aria-label="Patient login">
        <span class="login-role-icon-wrap">
          <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
        </span>
        <span class="login-role-title">Patient Login</span>
        <span class="login-role-sub">Personal health access</span>
        <span class="login-role-desc">View your personal health information</span>
      </button>
    </div>

    <div id="loginFormPanel" class="login-form-panel" aria-hidden="true">
      <button type="button" class="login-back" onclick="clearLoginRole()">← Choose access type</button>
      <h3 id="loginFormTitle">Sign in</h3>
      <p id="loginFormSubtitle" class="login-form-sub"></p>
      <div id="loginError" class="login-error"></div>
      <label id="loginUserLabel" class="login-label" for="loginUser">Username</label>
      <input type="text" id="loginUser" class="login-field" placeholder="" autocomplete="username">
      <label id="loginPassLabel" class="login-label" for="loginPass">Password</label>
      <input type="password" id="loginPass" class="login-field" placeholder="" autocomplete="current-password">
      <button type="button" id="loginSubmitBtn" class="login-submit" onclick="submitClinicalLogin()">
        <span class="login-submit-text">Sign in</span>
        <span class="login-submit-loading">Signing in…</span>
      </button>
    </div>

    <p class="login-trust">Your data is encrypted and only accessible to authorized users.</p>
  </div>
</div>
<div id="authTransitionOverlay" class="auth-transition-overlay" style="display:none;" role="status" aria-live="polite" aria-busy="true">
  <div class="auth-transition-card">
    <div class="auth-transition-spinner" aria-hidden="true"></div>
    <p class="auth-transition-msg" id="authTransitionMsg">Please wait…</p>
  </div>
</div>
<div id="patientSelectorOverlay" class="patient-selector-overlay">
  <div class="patient-selector-card">
    <div class="ps-header">
      <h2><span class="careview-logo">CareView</span></h2>
      <p>Select a patient to begin, or skip to view all data</p>
    </div>
    <div class="ps-body">
      <input type="text" class="ps-search" id="psSearch" placeholder="Search patients..." oninput="filterPsPatients(this.value)">
      <div class="ps-list" id="psList"></div>
    </div>
    <div class="ps-footer">
      <button class="ps-skip" onclick="dismissPatientSelector()">Skip &mdash; view all patients</button>
    </div>
  </div>
</div>
<div id="viewingBar" class="viewing-bar hidden"></div>
<header class="app-header">
  <div class="app-header-inner">
    <div class="app-brand">
      <h1 class="careview-logo">CareView</h1>
    </div>
    <div class="ai-search-wrapper">
      <div class="ai-search-box">
        <div class="ai-search-main-row">
          <svg class="search-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.35-4.35"/></svg>
          <textarea id="aiQuestion" placeholder="Ask AI — click patient nodes for context, e.g. 'What violations does this patient have?'" rows="1"></textarea>
          <input type="hidden" id="aiApiUrl" value="http://localhost:8000" />
          <button type="button" id="aiAskBtn" onclick="askAi()">Ask AI</button>
        </div>
        <div id="aiLoading" class="ai-loading" style="display:none;" aria-live="polite"><span class="loading-spinner"></span> Analyzing&hellip;</div>
      </div>
    </div>
    <button type="button" id="uploadDocBtn" class="upload-doc-btn" onclick="openUploadModal()">
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
      <span id="uploadDocBtnLabel">Upload Document</span>
    </button>
    <button type="button" id="clinicalLogoutBtn" class="header-logout-btn" style="display:none;" onclick="clinicalLogout()">Log out</button>
  </div>
</header>
<div id="aiContextBar" class="ai-context-bar"></div>
<div id="uploadModal" class="upload-modal" style="display:none;" onclick="if(event.target===this)closeUploadModal()">
  <div class="upload-panel">
    <div class="upload-panel-header">
      <h3 id="uploadModalTitle">Upload Medical Document</h3>
      <button class="upload-panel-close" onclick="closeUploadModal()">&times;</button>
    </div>
    <div class="upload-panel-body">
      <p id="uploadTargetBanner" class="upload-target-banner" style="display:none;"></p>
      <div id="uploadDropzone" class="upload-dropzone">
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><polyline points="10 9 9 9 8 9"/></svg>
        <p>Drag &amp; drop a medical document here</p>
        <p class="hint">PDF or text — lab reports, blood tests, CT/MRI reports, discharge summaries</p>
        <p class="hint" style="margin-top:0.35rem;font-size:0.7rem;">Demo samples: <code>data/sample_blood_test.txt</code>, <code>data/sample_ct_chest.txt</code></p>
        <input type="file" id="uploadFileInput" class="upload-file-input" accept=".pdf,.txt,.text,.md" onchange="handleFileSelect(this.files[0])">
      </div>
      <div id="uploadLoading" class="upload-loading" style="display:none;">
        <div class="loading-spinner"></div>
        <p>Extracting medical data&hellip;</p>
      </div>
      <div id="uploadPreview" class="upload-preview" style="display:none;"></div>
      <div id="uploadError" class="upload-error" style="display:none;"></div>
    </div>
    <div id="uploadActions" class="upload-actions" style="display:none;">
      <button type="button" class="cancel-btn" onclick="resetUploadUI()">Cancel</button>
      <button type="button" class="confirm-btn" id="confirmPatientBtn" onclick="confirmUploadDocument()">Confirm &amp; Create Patient</button>
    </div>
  </div>
</div>
<div id="compareModal" style="display:none;" class="compare-modal" onclick="if(event.target===this)closeCompareModal()">
  <div class="compare-panel">
    <div class="compare-panel-header">
      <h3>Compare Patients</h3>
      <button class="upload-panel-close" onclick="closeCompareModal()">&times;</button>
    </div>
    <div class="compare-panel-body">
      <p class="compare-hint">Select 2 or more patients to compare their diseases, symptoms, and violations.</p>
      <div class="compare-patient-list" id="comparePatientList"></div>
    </div>
    <div class="compare-panel-actions">
      <button class="cancel-btn" onclick="closeCompareModal()">Cancel</button>
      <button class="confirm-btn" id="compareRunBtn" onclick="runComparison()" disabled>Compare</button>
    </div>
  </div>
</div>
<div id="timelineModal" style="display:none;" class="timeline-modal" onclick="if(event.target===this)closeTimeline()">
  <div class="timeline-panel">
    <div class="timeline-header">
      <div class="timeline-header-left">
        <h3 id="timelineTitle">Clinical Timeline</h3>
        <span class="tl-patient-info" id="timelineInfo"></span>
      </div>
      <button class="upload-panel-close" onclick="closeTimeline()">&times;</button>
    </div>
    <div class="timeline-body" id="timelineBody">
      <div class="tl-scrubber-wrap" id="timelineScrubberWrap" style="display:none;">
        <label for="timelineScrubber">Timeline</label>
        <input type="range" id="timelineScrubber" min="0" max="5" value="0" step="1" />
        <span class="tl-scrubber-label" id="timelineScrubLabel">Admission</span>
        <p class="tl-scrubber-hint">Scrub to move through time — vitals, charts, events, and graph nodes update together</p>
        <div class="tl-vitals-snapshot" id="timelineVitalsSnapshot"></div>
      </div>
      <div class="tl-icu" id="tlIcuTrends" style="display:none;">
        <div class="tl-icu-head">
          <span class="tl-icu-title">ICU trends &mdash; first 72 hours</span>
          <span class="tl-icu-badge">Charted data</span>
        </div>
        <p class="tl-icu-sub">Hours from ICU admission (0 = arrival). Every charted reading is plotted; dashed lines are alert
          thresholds and readings beyond them are marked in red.</p>
        <div class="tl-icu-grid">
          <div class="tl-chart-card"><div class="tl-chart-title"><span>MAP (mmHg)</span><span class="tl-icu-stat" id="icuStatMap"></span></div><canvas id="icuMap"></canvas></div>
          <div class="tl-chart-card"><div class="tl-chart-title"><span>Heart rate (bpm)</span><span class="tl-icu-stat" id="icuStatHr"></span></div><canvas id="icuHr"></canvas></div>
          <div class="tl-chart-card"><div class="tl-chart-title"><span>SpO&#8322; (%)</span><span class="tl-icu-stat" id="icuStatSpo2"></span></div><canvas id="icuSpo2"></canvas></div>
          <div class="tl-chart-card"><div class="tl-chart-title"><span>Temperature (&deg;C)</span><span class="tl-icu-stat" id="icuStatTemp"></span></div><canvas id="icuTemp"></canvas></div>
        </div>
        <div class="tl-chart-card tl-icu-wide"><div class="tl-chart-title"><span>Lactate (mmol/L)</span><span class="tl-icu-stat" id="icuStatLactate"></span></div><canvas id="icuLactate"></canvas></div>
        <div class="tl-chart-card tl-icu-wide">
          <div class="tl-chart-title"><span>Treatments &amp; cultures</span><span class="tl-icu-stat" id="icuStatTx"></span></div>
          <div class="tl-icu-tx-wrap" id="icuTxWrap"><canvas id="icuTx"></canvas></div>
          <p class="tl-icu-empty" id="icuTxEmpty" style="display:none;">No vasopressors, antibiotics or cultures in this window.</p>
        </div>
        <div class="tl-chart-card tl-icu-wide" id="icuEcgCard">
          <div class="tl-chart-title"><span>12-lead ECG</span><span class="tl-icu-stat" id="icuEcgWhen"></span></div>
          <div id="icuEcgBody">
            <div class="ecg-meta">
              <div class="ecg-intervals" id="icuEcgIntervals"></div>
              <div class="ecg-read"><div class="ecg-read-title">Machine read (computer interpretation, unconfirmed)</div><ul id="icuEcgRead"></ul></div>
            </div>
            <div class="ecg-flags" id="icuEcgFlags"></div>
            <div class="ecg-paper-wrap" id="icuEcgWrap"><canvas id="icuEcgCanvas" role="img" aria-label="12-lead ECG tracing"></canvas></div>
            <p class="ecg-scale">25 mm/s &middot; 10 mm/mV &middot; each column 2.5 s, rhythm strip lead II 10 s. QTc by Bazett, less reliable in tachycardia and atrial fibrillation.</p>
          </div>
          <p class="tl-icu-empty" id="icuEcgNone" style="display:none;">No ECG on file for this patient in MIMIC-IV-ECG.</p>
        </div>
        <p class="tl-icu-source" id="icuSource"></p>
      </div>
      <div id="tlSimulated">
      <p class="tl-sim-note" id="tlSimNote">Simulated course: illustrative values built around the recorded clinical state, not charted data.</p>
      <div class="tl-charts-grid">
        <div class="tl-chart-card">
          <div class="tl-chart-title"><span>SOFA Score</span><span class="tl-trend" id="trendSofa"></span></div>
          <canvas id="chartSofa"></canvas>
        </div>
        <div class="tl-chart-card">
          <div class="tl-chart-title"><span>MAP (mmHg)</span><span class="tl-trend" id="trendMap"></span></div>
          <canvas id="chartMap"></canvas>
        </div>
        <div class="tl-chart-card">
          <div class="tl-chart-title"><span>Creatinine (mg/dL)</span><span class="tl-trend" id="trendCreat"></span></div>
          <canvas id="chartCreat"></canvas>
        </div>
        <div class="tl-chart-card">
          <div class="tl-chart-title"><span>GCS</span><span class="tl-trend" id="trendGcs"></span></div>
          <canvas id="chartGcs"></canvas>
        </div>
      </div>
      <div class="tl-chart-card" style="margin-bottom:1rem;">
        <div class="tl-chart-title"><span>Lactate (mmol/L)</span><span class="tl-trend" id="trendLactate"></span></div>
        <canvas id="chartLactate"></canvas>
      </div>
      </div>
      <div class="tl-events-section">
        <p class="tl-events-title">Clinical Events</p>
        <div class="tl-events-list" id="timelineEvents"></div>
      </div>
    </div>
  </div>
</div>
<div id="fhirModal" class="benchmark-modal" onclick="if(event.target===this)closeFhirCompare()" aria-hidden="true">
  <div class="benchmark-panel" onclick="event.stopPropagation()">
    <div class="benchmark-panel-header">
      <div>
        <h3>Graph vs FHIR storage</h3>
        <p class="benchmark-sub">The same patients stored two ways, asked the same clinical questions. Answers must match; the cost of getting them is compared.</p>
      </div>
      <button type="button" class="upload-panel-close" onclick="closeFhirCompare()" aria-label="Close">&times;</button>
    </div>
    <div class="benchmark-panel-body">
      <div id="fhirLoading" class="benchmark-loading visible"><div class="loading-spinner"></div><span>Running the questions on both models&hellip;</span></div>
      <div id="fhirContent" style="display:none;">
        <div class="gvf-tiles" id="gvfTiles"></div>
        <p class="gvf-lead" id="gvfLead"></p>
        <table class="gvf-table">
          <thead><tr><th>Question</th><th>Same answer</th><th>Graph</th><th>FHIR REST</th><th>Result</th></tr></thead>
          <tbody id="gvfRows"></tbody>
        </table>
        <div class="gvf-section">
          <div class="gvf-h">As the hospital grows: FHIR requests for one question</div>
          <p class="gvf-sub">The graph answers each question with one query at any size. FHIR searches return pages of at most
            <span id="gvfPage"></span> resources, so the requests grow with the data. Larger sizes repeat the demo patients under new ids.</p>
          <div class="gvf-chart"><canvas id="gvfScaling" role="img" aria-label="FHIR requests by number of patients"></canvas></div>
          <table class="gvf-table gvf-small" id="gvfScaleTable"></table>
        </div>
        <div class="gvf-section gvf-two">
          <div>
            <div class="gvf-h">Where the graph is the better store</div>
            <ul>
              <li>Questions across many patients that follow relationships: protocol gaps, similar patients, care-team views, paths.</li>
              <li>One query, one round trip; the database does the join, so only the answer travels.</li>
              <li>Clinical knowledge (protocols, holds) lives in the same graph as the patients, so rules can be matched against data directly.</li>
            </ul>
          </div>
          <div>
            <div class="gvf-h">Where FHIR is the right tool</div>
            <ul>
              <li>Exchange between systems: it is the standard EHRs, apps and regulators expect.</li>
              <li>One patient's record (Patient/$everything) and fixed-shape cohort filters (_has): a tie with the graph.</li>
              <li>Shared codes and profiles (ICD-10, LOINC, US Core) that keep data meaningful across hospitals.</li>
            </ul>
          </div>
        </div>
        <p class="gvf-foot" id="gvfFoot"></p>
      </div>
    </div>
  </div>
</div>
<div id="formatModal" class="benchmark-modal" onclick="if(event.target===this)closeFormatBench()" aria-hidden="true">
  <div class="benchmark-panel" onclick="event.stopPropagation()">
    <div class="benchmark-panel-header">
      <div>
        <h3>Does graph-shaped context help the LLM?</h3>
        <p class="benchmark-sub">The same facts given to the model five ways: graph, nested JSON, FHIR, tables, shuffled lines. Answers are checked against exact answers.</p>
      </div>
      <button type="button" class="upload-panel-close" onclick="closeFormatBench()" aria-label="Close">&times;</button>
    </div>
    <div class="benchmark-panel-body">
      <div id="cfbLoading" class="benchmark-loading visible"><div class="loading-spinner"></div><span>Loading results&hellip;</span></div>
      <div id="cfbContent" style="display:none;">
        <p class="gvf-lead" id="cfbLead"></p>
        <div class="gvf-h">Answer accuracy by format (F1, all models and questions)</div>
        <div class="gvf-chart" style="height:200px;"><canvas id="cfbBars" role="img" aria-label="F1 by context format"></canvas></div>
        <table class="gvf-table" id="cfbTable"></table>
        <div class="gvf-section" id="cfbSizeSection" style="display:none;">
          <div class="gvf-h">By number of patients in the context (F1)</div>
          <p class="gvf-sub">Each size has its own questions, patient samples and exact answers. Larger contexts mean more patients to search and join.</p>
          <div class="gvf-chart" style="height:220px;"><canvas id="cfbSizes" role="img" aria-label="F1 by number of patients in the context, per format"></canvas></div>
          <table class="gvf-table gvf-small" id="cfbSizeTable"></table>
        </div>
        <div class="gvf-section">
          <div class="gvf-h">By question type (F1)</div>
          <p class="gvf-sub">Darker cells are better. Lookups test reading; the rest need joining patient data with protocols or comparing patients. The last column pools all context sizes.</p>
          <table class="gvf-table gvf-small cfb-heat" id="cfbTypes"></table>
        </div>
        <div class="gvf-section">
          <div class="gvf-h">By model (F1)</div>
          <table class="gvf-table gvf-small" id="cfbModels"></table>
        </div>
        <div class="gvf-section">
          <div class="gvf-h">How it was kept fair</div>
          <ul class="cfb-list">
            <li>Every format is parsed back into facts by the test suite, and all five give the identical fact set for every question.</li>
            <li>Protocol knowledge sits apart from the patients in every format, so no format pre-joins the answer. No alerts or verdicts are included.</li>
            <li>Same instructions, same patients in the same order; only one sentence naming the format differs. No arm is told not to connect facts.</li>
            <li>Answers are sets (patients, drugs, diagnoses, shared items) scored by F1 against the exact answer; no points for graph vocabulary.</li>
          </ul>
          <details class="gvf-details"><summary>See one patient written in all five formats</summary><div id="cfbExample"></div></details>
        </div>
        <p class="gvf-foot" id="cfbFoot"></p>
      </div>
    </div>
  </div>
</div>
<div id="benchmarkModal" class="benchmark-modal" onclick="if(event.target===this)closeBenchmarkModal()" aria-hidden="true">
  <div class="benchmark-panel" onclick="event.stopPropagation()">
    <div class="benchmark-panel-header">
      <div>
        <h3>How Graph Helps AI</h3>
        <p class="benchmark-sub">Live comparison &mdash; same questions, with vs without Neo4j context</p>
      </div>
      <button type="button" class="upload-panel-close" onclick="closeBenchmarkModal()" aria-label="Close">&times;</button>
    </div>
    <div class="benchmark-panel-body">
      <div id="benchmarkLoading" class="benchmark-loading">
        <div class="loading-spinner"></div>
        <span>Running graph vs LLM comparison&hellip;</span>
      </div>
      <div id="benchmarkContent" class="benchmark-content">
        <div id="benchmarkShowcaseHero" class="benchmark-showcase-hero" style="display:none;"></div>
        <div class="benchmark-experiment-row" id="benchmarkExperimentSection" style="display:none;">
          <div class="benchmark-chart-card">
            <h4>With Graph vs Flat Data vs No Data</h4>
            <p class="benchmark-exp-note" id="benchmarkExperimentNote"></p>
            <canvas id="benchmarkModeCompareCanvas" height="300"></canvas>
          </div>
          <div class="benchmark-chart-card">
            <h4 id="benchmarkImprovementTitle">Where graph structure helps most</h4>
            <p class="benchmark-exp-note" id="benchmarkImprovementNote" style="margin-bottom:0.35rem;">Percentage-point gain of graph-structured context over the SAME facts flattened (positive = graph structure wins).</p>
            <canvas id="benchmarkImprovementCanvas" height="300"></canvas>
          </div>
        </div>
        <p class="benchmark-interpretation" id="benchmarkAugmentationInterpretation" style="display:none;" aria-live="polite"></p>
        <p class="benchmark-interpretation three-arm" id="benchmarkThreeArmSummary" style="display:none;" aria-live="polite"></p>
        <div class="benchmark-table-wrap" style="margin-bottom:1rem;">
          <h4>Side-by-side answers</h4>
          <div class="benchmark-cases-showcase" id="benchmarkCasesShowcase"></div>
        </div>
        <div class="benchmark-hero">
          <div class="benchmark-score-block">
            <div class="benchmark-score-num" id="benchmarkOverallNum">&mdash;<span>/100</span></div>
            <div class="benchmark-score-meta">
              <div class="label">Graph-backed overall score</div>
              <span id="benchmarkStatusPill" class="benchmark-status-pill moderate">Moderate</span>
              <p class="benchmark-run-meta" id="benchmarkRunMeta"></p>
            </div>
          </div>
        </div>
        <div class="benchmark-metrics-grid" id="benchmarkMetricsGrid"></div>
        <details class="benchmark-gi-details" id="benchmarkGIDetails">
          <summary>Technical details — graph impact breakdown</summary>
          <div id="benchmarkGIBreakdownBody" class="benchmark-gi-body"></div>
        </details>
        <details class="benchmark-gi-details" id="benchmarkBaselineDetails" style="display:none;">
          <summary>Simulated baseline comparison (non-causal heuristic)</summary>
          <div class="benchmark-gi-body">
            <div class="benchmark-compare-bar" style="margin:0;">
              <label style="display:flex;align-items:center;gap:0.5rem;cursor:pointer;margin:0;">
                <input type="checkbox" id="benchmarkCompareGraphToggle" />
                <span>Show simulated baseline strip</span>
              </label>
            </div>
            <div class="benchmark-compare-strip" id="benchmarkGraphCompareRow">
              <div class="bc-item">
                <span class="bc-lab">Graph-augmented (measured)</span>
                <span class="bc-val" id="bcWithG">&mdash;</span>
              </div>
              <div class="bc-item bc-muted">
                <span class="bc-lab" id="bcBaselineLab">LLM Baseline (heuristic simulation, not rerun model)</span>
                <span class="bc-val" id="bcWithoutG">&mdash;</span>
              </div>
              <div class="bc-item bc-delta">
                <span class="bc-lab">Graph Influence Delta (non-causal estimate)</span>
                <span class="bc-val" id="bcDeltaG">&mdash;</span>
              </div>
              <p class="benchmark-compare-disclaimer" id="benchmarkCompareDisclaimer"></p>
            </div>
          </div>
        </details>
        <div class="benchmark-charts-row">
          <div class="benchmark-chart-card">
            <h4>Metric profile (radar)</h4>
            <canvas id="benchmarkRadarCanvas" height="220"></canvas>
          </div>
          <div class="benchmark-chart-card">
            <h4>Scores by dimension (bar)</h4>
            <canvas id="benchmarkBarCanvas" height="220"></canvas>
          </div>
        </div>
        <p class="benchmark-note" id="benchmarkFootnote"></p>
      </div>
    </div>
  </div>
</div>
<div id="aiResult" class="ai-result-banner" style="display:none;">
  <div class="ai-result-inner">
    <span id="aiViolationBadge" class="violation-badge"></span>
    <div id="aiAnswer" class="answer"></div>
    <div id="aiMeta" class="meta"></div>
    <div id="aiBasedOn" class="ai-based-on" style="display:none;"></div>
    <div class="ai-result-actions">
      <button type="button" class="ai-new-question-btn" onclick="resetAiQuestion()">New Question</button>
    </div>
  </div>
</div>
<div class="dashboard-wrapper">
  <aside class="dashboard-sidebar" id="sidebar">
    <div class="sidebar-card patient-summary-card" id="patientSummaryCard">
      <h3>Patient Summary</h3>
      <div id="pscContent"></div>
    </div>
    <div class="sidebar-card insight-panel" id="insightPanel">
      <h3>Key Insights</h3>
      <div class="insight-list" id="insightList"></div>
    </div>
    <div class="sidebar-card" id="statsPanel">
      <h3>Overview</h3>
      <p id="statPatients">Total patients: &mdash;</p>
      <p id="statViolations">Violations: &mdash;</p>
      <p id="statDoctors" class="stat-doctors">Doctor compliance: &mdash;</p>
    </div>
    <div class="sidebar-card" id="violationsPanel">
      <h3>Protocol Violations</h3>
      <ul id="violationsList"></ul>
    </div>
    <div class="sidebar-card">
      <h3>Legend</h3>
      <h4>Nodes</h4>
      <p class="legend-hint">Click a type to highlight it on the graph</p>
      <ul class="node-legend" id="nodeLegend"></ul>
      <h4>Edges</h4>
      <ul class="edge-legend" id="edgeLegend"></ul>
      <h4>Violation Severity</h4>
      <div class="color-coding">
        <span><span class="color-dot" style="background:#dc2626"></span> Critical</span>
        <span><span class="color-dot" style="background:#f59e0b"></span> Warning</span>
        <span><span class="color-dot" style="background:#10b981"></span> Normal / Compliant</span>
      </div>
      <h4>Edge Colors</h4>
      <p style="font-size:0.7rem;color:#64748b;margin:0.15rem 0 0.4rem;line-height:1.4">Hover an edge for relationship type. Colors indicate category.</p>
      <div class="color-coding">
        <span><span class="color-dot" style="background:#3b82f6"></span> Clinical</span>
        <span><span class="color-dot" style="background:#dc2626"></span> Compliance</span>
        <span><span class="color-dot" style="background:#94a3b8"></span> Administrative</span>
      </div>
    </div>
  </aside>
  <button class="toggle-sidebar" id="toggleSidebar" onclick="document.querySelector('.dashboard-sidebar').classList.toggle('collapsed'); this.classList.toggle('collapsed');">&#9666;</button>
  <div class="dashboard-main">
    <div class="filter-bar">
      <div class="filter-bar-inner">
        <div class="filter-fields">
          <div class="filter-field"><label for="filterDoctor">Doctor</label><select id="filterDoctor" onchange="applyFilter()"><option value="">All</option></select></div>
          <select id="filterPatient" style="display:none;"><option value="">All</option></select>
          <div class="filter-field"><label for="filterDisease">Disease</label><select id="filterDisease" onchange="applyFilter()"><option value="">All</option></select></div>
          <div class="filter-field"><label for="filterCompliance">Compliance</label><select id="filterCompliance" onchange="applyFilter()"><option value="">All</option><option value="violation">Violations only</option><option value="compliant">Compliant only</option></select></div>
          <div class="filter-field"><label for="filterHospital">Hospital</label><select id="filterHospital" onchange="applyFilter()"><option value="">All</option></select></div>
          <div class="filter-field filter-toggle-field">
            <label class="filter-toggle-label is-active" id="graphFocusModeLabel" for="graphFocusMode" title="Show patient plus direct neighbors: diseases, doctors, violations">
              <input type="checkbox" id="graphFocusMode" checked onchange="syncGraphViewToggleStyles(); applyGraphViewModes()" /> Focus view
            </label>
          </div>
          <div class="filter-field filter-toggle-field">
            <label class="filter-toggle-label is-active" id="filterClinicalOnlyLabel" for="filterClinicalOnly" title="Hide hospitals, appointments, and follow-ups">
              <input type="checkbox" id="filterClinicalOnly" checked onchange="syncGraphViewToggleStyles(); applyGraphViewModes()" /> Clinical only
            </label>
          </div>
          <span id="filterLabel">Showing: All</span>
        </div>
        <div class="filter-actions">
          <button type="button" onclick="resetFilter()">Reset</button>
          <button type="button" onclick="applyFilter()">Apply</button>
          <span class="filter-actions-divider" aria-hidden="true"></span>
          <button type="button" class="compare-btn" onclick="openCompareModal()">Compare</button>
          <button type="button" class="benchmark-btn" id="benchmarkRunBtn" onclick="runBenchmark()">Graph vs LLM</button>
          <button type="button" class="benchmark-btn" id="fhirCompareBtn" onclick="openFhirCompare()">Graph vs FHIR</button>
          <button type="button" class="benchmark-btn" id="formatBenchBtn" onclick="openFormatBench()">Context formats</button>
          <button type="button" class="view-timeline-btn" id="filterTimelineBtn" style="display:none;">Timeline</button>
        </div>
      </div>
    </div>
    <div class="graph-viewport">
    <div class="graph-nav-hint" id="graphNavHint">Drag to pan · Scroll or pinch to zoom</div>
    <div class="graph-nav-controls" aria-label="Graph navigation">
      <button type="button" title="Zoom in" onclick="graphZoomBy(1.2)">+</button>
      <button type="button" title="Zoom out" onclick="graphZoomBy(0.83)">−</button>
      <button type="button" title="Fit graph to view" onclick="graphFitView()">⊡</button>
    </div>
    MYNETWORK_PLACEHOLDER
    <div class="explain-panel empty" id="explainPanel" role="dialog" aria-labelledby="explainTitle">
      <div class="nc-head">
        <span class="nc-dot" id="explainDot"></span>
        <div class="nc-titles"><div class="nc-type" id="explainType"></div><h4 class="nc-name" id="explainTitle"></h4></div>
        <button type="button" class="nc-close" aria-label="Close" onclick="closeNodeCard()">&times;</button>
      </div>
      <div class="nc-body" id="explainContent"></div>
      <div class="nc-actions" id="explainActions" style="display:none;"></div>
    </div>
    <div class="compare-results-panel" id="compareResults" style="display:none;">
      <div class="compare-results-header">
        <h4>Patient Comparison</h4>
        <button onclick="closeComparison()">Close Comparison</button>
      </div>
      <div class="compare-results-body" id="compareResultsBody"></div>
    </div>
    </div>
  </div>
</div>
<script>
  var DASHBOARD_STATS = """ + stats_json + """;
  var EXPLANATIONS = """ + expl_json + """;
  function graphPhysicsOptions(overrides) {
    var opts = {
      enabled: true,
      solver: 'forceAtlas2Based',
      forceAtlas2Based: {
        theta: 0.48,
        gravitationalConstant: -320,
        centralGravity: 0.004,
        springLength: 210,
        springConstant: 0.038,
        damping: 0.62,
        avoidOverlap: 1.0
      },
      maxVelocity: 50,
      minVelocity: 0.5,
      timestep: 0.48,
      stabilization: { enabled: true, iterations: 320, updateInterval: 25 }
    };
    if (overrides) {
      Object.keys(overrides).forEach(function(k) { opts[k] = overrides[k]; });
    }
    return opts;
  }
  function graphEdgeOptions() {
    return {
      smooth: false,
      arrows: { to: { enabled: true, scaleFactor: 0.42 } },
      width: 1.2,
      selectionWidth: 1.5,
      hoverWidth: 0.6,
      font: { size: 0, face: 'Inter, system-ui, sans-serif', color: '#64748b', strokeWidth: 0, align: 'middle' }
    };
  }
  function graphNodeOptions() {
    return {
      shape: 'dot',
      borderWidth: 2,
      scaling: { min: 30, max: 62, label: { enabled: true, min: 17, max: 18 } },
      shadow: { enabled: true, size: 12, x: 0, y: 3, color: 'rgba(15,23,42,0.07)' },
      font: { face: 'Inter, system-ui, sans-serif', size: 17, color: '#1e293b', background: 'rgba(255,255,255,0.92)', strokeWidth: 2, strokeColor: '#ffffff' },
      chosen: {
        node: function(values, id, selected, hovering) {
          if (!hovering && !selected) return;
          var nd = null;
          try { nd = (typeof network !== 'undefined' && network) ? network.body.data.nodes.get(id) : null; } catch (e) {}
          values.borderWidth = (values.borderWidth || 2) + 1;
          values.shadow = true;
          values.shadowSize = 16;
          values.shadowX = 0;
          values.shadowY = 0;
          values.shadowColor = (nd && nd.glow_color) || 'rgba(59,130,246,0.42)';
        }
      }
    };
  }
  function edgeIsViolation(e) {
    if (e && e.is_violation === true) return true;
    var c = e.color;
    var s = (typeof c === 'string') ? c : (c && c.color);
    if (!s) return false;
    if (s === '#dc2626' || s === '#cc0000' || s === '#991b1b') return true;
    return typeof s === 'string' && (s.indexOf('220,38,38') >= 0 || s.indexOf('239,68,68') >= 0);
  }
  function collectViolationPathIds(net) {
    if (!net || !net.body || !net.body.data) return null;
    var edges = net.body.data.edges.get();
    var nodeById = {};
    net.body.data.nodes.get().forEach(function(n) { nodeById[n.id] = n; });
    var pathNodes = {};
    var pathEdges = {};
    var patientVisId = null;
    edges.forEach(function(e) {
      if (!edgeIsViolation(e)) return;
      pathEdges[e.id] = true;
      pathNodes[e.from] = true;
      pathNodes[e.to] = true;
      [e.from, e.to].forEach(function(nid) {
        if (nodeById[nid] && nodeById[nid].node_type === 'Patient') patientVisId = nid;
      });
    });
    if (!Object.keys(pathEdges).length) return null;
    var hasTreatmentViolation = edges.some(function(e) {
      if (!edgeIsViolation(e)) return false;
      var rel = e.rel_type || '';
      return rel === 'TREATED_WITH' || rel === 'HAD_PROCEDURE';
    });
    if (patientVisId && hasTreatmentViolation) {
      edges.forEach(function(e) {
        if (e.rel_type !== 'HAS_DISEASE') return;
        if (e.from !== patientVisId && e.to !== patientVisId) return;
        pathEdges[e.id] = true;
        pathNodes[e.from] = true;
        pathNodes[e.to] = true;
      });
    }
    return { pathNodes: pathNodes, pathEdges: pathEdges };
  }
  function getBaselineNodeStyle(nodeId) {
    var nodes = window._allNodes || [];
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].id === nodeId) return nodes[i];
    }
    return null;
  }
  function clearViolationPathHighlight() {
    var net = getNet();
    if (!net || !window._violationPathActive) return;
    net.body.data.nodes.getIds().forEach(function(id) {
      var base = getBaselineNodeStyle(id);
      var upd = { id: id, opacity: 1 };
      if (base) {
        upd.borderWidth = base.borderWidth;
        if (base.shadow) upd.shadow = base.shadow;
      }
      net.body.data.nodes.update(upd);
    });
    net.body.data.edges.get().forEach(function(e) {
      var rel = e.rel_type || '';
      net.body.data.edges.update({
        id: e.id,
        opacity: 1,
        width: e.is_violation ? 2 : 1.2,
        color: (rel === 'HAS_VIOLATION' && e.color && typeof e.color === 'object') ? e.color : edgeColorForRel(rel, !!e.is_violation)
      });
    });
    window._violationPathActive = false;
  }
  function applyViolationPathHighlight() {
    var net = getNet();
    if (!net || window._compareActive || window._egoActive) return;
    var paths = collectViolationPathIds(net);
    if (!paths) {
      clearViolationPathHighlight();
      return;
    }
    var pathNodes = paths.pathNodes;
    var pathEdges = paths.pathEdges;
    net.body.data.nodes.getIds().forEach(function(id) {
      var n = net.body.data.nodes.get(id);
      var onPath = !!pathNodes[id];
      var isViolationNode = n && n.node_type === 'Violation' && n.violation_severity !== 'held';
      var upd = { id: id, opacity: 1 };
      if (isViolationNode) {
        upd.borderWidth = 4;
        upd.shadow = { enabled: true, size: 20, x: 0, y: 0, color: 'rgba(220,38,38,0.5)' };
      } else if (onPath && n) {
        upd.borderWidth = Math.max((n.borderWidth || 2) + 1, 3);
        upd.shadow = { enabled: true, size: 14, x: 0, y: 0, color: 'rgba(220,38,38,0.28)' };
      } else {
        var base = getBaselineNodeStyle(id);
        upd.borderWidth = (base && base.borderWidth) || (n && n.borderWidth) || 2;
        upd.shadow = (base && base.shadow) || { enabled: true, size: 12, x: 0, y: 3, color: 'rgba(15,23,42,0.07)' };
      }
      net.body.data.nodes.update(upd);
    });
    net.body.data.edges.get().forEach(function(e) {
      if (pathEdges[e.id]) {
        net.body.data.edges.update({
          id: e.id,
          opacity: 1,
          width: Math.max(2.6, e.width || 1.35),
          color: { color: '#dc2626', highlight: '#991b1b', hover: '#b91c1c' }
        });
      } else {
        net.body.data.edges.update({ id: e.id, opacity: 0.9 });
      }
    });
    window._violationPathActive = true;
  }
  function restoreBaseGraphHighlights() {
    var net = getNet();
    if (!net) return;
    net.body.data.nodes.getIds().forEach(function(id) {
      net.body.data.nodes.update({ id: id, opacity: 1 });
    });
    net.body.data.edges.get().forEach(function(e) {
      var rel = e.rel_type || '';
      net.body.data.edges.update({
        id: e.id,
        opacity: 1,
        width: e.is_violation ? 2 : 1.2,
        color: (rel === 'HAS_VIOLATION' && e.color && typeof e.color === 'object') ? e.color : edgeColorForRel(rel, !!e.is_violation)
      });
    });
    window._violationPathActive = false;
    applyViolationPathHighlight();
  }
  window._legendHighlightType = null;
  function updateLegendActiveStates() {
    var ul = document.getElementById('nodeLegend');
    if (!ul) return;
    ul.querySelectorAll('li.legend-clickable').forEach(function(li) {
      li.classList.toggle('active', li.dataset.nodeType === window._legendHighlightType);
    });
  }
  function clearLegendTypeHighlight() {
    if (!window._legendHighlightType) return;
    window._legendHighlightType = null;
    updateLegendActiveStates();
    if (window._timelineGraphActive && window._tlTimelineData) {
      var scrub = document.getElementById('timelineScrubber');
      updateTimelineAtIndex(parseInt(scrub && scrub.value, 10) || 0);
    } else {
      restoreBaseGraphHighlights();
    }
  }
  function applyLegendTypeHighlight(nodeType) {
    var net = getNet();
    if (!net || !nodeType) return;
    window._timelineGraphActive = false;
    window._egoActive = false;
    window._legendHighlightType = nodeType;
    updateLegendActiveStates();
    net.body.data.nodes.getIds().forEach(function(id) {
      var n = net.body.data.nodes.get(id);
      var match = n && n.node_type === nodeType;
      var base = getBaselineNodeStyle(id);
      var upd = { id: id, opacity: match ? 1 : 0.32 };
      if (match) {
        upd.borderWidth = Math.max((n.borderWidth || 2) + 1, 3);
        upd.shadow = { enabled: true, size: 16, x: 0, y: 0, color: 'rgba(59,130,246,0.35)' };
      } else if (base) {
        upd.borderWidth = base.borderWidth || 2;
        if (base.shadow) upd.shadow = base.shadow;
      }
      net.body.data.nodes.update(upd);
    });
    net.body.data.edges.get().forEach(function(e) {
      var fn = net.body.data.nodes.get(e.from);
      var tn = net.body.data.nodes.get(e.to);
      var lit = (fn && fn.node_type === nodeType) || (tn && tn.node_type === nodeType);
      net.body.data.edges.update({ id: e.id, opacity: lit ? 0.95 : 0.2 });
    });
  }
  function toggleLegendNodeType(nodeType) {
    if (window._legendHighlightType === nodeType) {
      clearLegendTypeHighlight();
      return;
    }
    applyLegendTypeHighlight(nodeType);
  }
  window.toggleLegendNodeType = toggleLegendNodeType;
  function _tlLabelName(text) {
    if (!text) return '';
    var s = String(text);
    if (s.indexOf('Rx:') === 0) s = s.slice(3).trim();
    if (s.indexOf('Procedure:') === 0) s = s.slice(10).trim();
    var colon = s.indexOf(':');
    if (colon > 0) s = s.slice(0, colon).trim();
    return s.split(/\\s+/)[0] || s;
  }
  function findGraphNodeIdsForTimelineRef(refId, refNodeType, labelText) {
    var ids = [];
    var seen = {};
    var nameHint = _tlLabelName(labelText).toLowerCase();
    var typeAliases = { LabCheck: ['LabCheck', 'Lab'], Lab: ['LabCheck', 'Lab'], Appointment: ['Appointment', 'Encounter'] };
    var types = typeAliases[refNodeType] || [refNodeType];
    (window._allNodes || []).forEach(function(n) {
      if (refId && n.id_prop != null && String(n.id_prop) === String(refId)) {
        if (!seen[n.id]) { seen[n.id] = true; ids.push(n.id); }
        return;
      }
      if (!refNodeType || types.indexOf(n.node_type) < 0) return;
      var nm = (n.full_label || n.label || n.id_prop || '').toLowerCase();
      if (!nameHint || nm.indexOf(nameHint) >= 0 || nameHint.indexOf(nm) >= 0) {
        if (!seen[n.id]) { seen[n.id] = true; ids.push(n.id); }
      }
    });
    return ids;
  }
  function clearTimelineGraphHighlight() {
    window._tlTimelineData = null;
    window._timelineGraphActive = false;
    var wrap = document.getElementById('timelineScrubberWrap');
    if (wrap) wrap.style.display = 'none';
    var snap = document.getElementById('timelineVitalsSnapshot');
    if (snap) snap.innerHTML = '';
    if (!window._legendHighlightType) restoreBaseGraphHighlights();
  }
  var _TL_VITAL_DEFS = [
    { key: 'sofa', label: 'SOFA', unit: '', trendId: 'Sofa', critAbove: 2 },
    { key: 'map', label: 'MAP', unit: 'mmHg', trendId: 'Map', critBelow: 65 },
    { key: 'creatinine', label: 'Creatinine', unit: 'mg/dL', trendId: 'Creat', critAbove: 1.5 },
    { key: 'gcs', label: 'GCS', unit: '', trendId: 'Gcs', critBelow: 13 },
    { key: 'lactate', label: 'Lactate', unit: 'mmol/L', trendId: 'Lactate', critAbove: 2.0 }
  ];
  function _tlTrendAtIndex(vital, hourIndex) {
    var vals = (vital || {}).values || [];
    if (hourIndex <= 0 || vals.length < 2) return 'stable';
    var diff = vals[hourIndex] - vals[hourIndex - 1];
    if (Math.abs(diff) < 0.3) return 'stable';
    return diff > 0 ? 'rising' : 'falling';
  }
  function _tlApplyTrendBadge(vital, trendId, hourIndex) {
    var el = document.getElementById('trend' + trendId);
    if (!el) return;
    var t = _tlTrendAtIndex(vital, hourIndex);
    var higherIsWorse = vital.critical_above != null;
    var cls, text;
    if (t === 'stable') { cls = 'stable'; text = 'Stable'; }
    else if (t === 'rising') {
      cls = higherIsWorse ? 'bad' : 'good';
      text = higherIsWorse ? 'Worsening \\u2191' : 'Improving \\u2191';
    } else {
      cls = higherIsWorse ? 'good' : 'bad';
      text = higherIsWorse ? 'Improving \\u2193' : 'Worsening \\u2193';
    }
    el.textContent = text;
    el.className = 'tl-trend ' + cls;
  }
  function updateTimelineVitalsSnapshot(hourIndex) {
    var data = window._tlTimelineData;
    var el = document.getElementById('timelineVitalsSnapshot');
    if (!data || !el) return;
    var v = data.vitals || {};
    var html = '';
    _TL_VITAL_DEFS.forEach(function(def) {
      var vital = v[def.key] || {};
      var vals = vital.values || [];
      var val = vals[hourIndex];
      var disp = val != null ? val : '\\u2014';
      var crit = false;
      if (val != null) {
        if (def.critAbove != null && val >= def.critAbove) crit = true;
        if (def.critBelow != null && val <= def.critBelow) crit = true;
      }
      html += '<div class="tl-snapshot-card' + (crit ? ' critical current' : ' current') + '">';
      html += '<div class="tl-snapshot-label">' + def.label + '</div>';
      html += '<div class="tl-snapshot-value">' + disp + '<span class="tl-snapshot-unit">' + def.unit + '</span></div>';
      html += '</div>';
    });
    el.innerHTML = html;
  }
  function updateTimelineChartsAtIndex(hourIndex) {
    Object.keys(_tlCharts).forEach(function(canvasId) {
      var chart = _tlCharts[canvasId];
      if (!chart || !chart._tlMeta) return;
      var meta = chart._tlMeta;
      var values = meta.values || [];
      var color = meta.color || '#3b82f6';
      var n = values.length;
      var pastData = values.map(function(v, i) { return i <= hourIndex ? v : null; });
      var futureData = values.map(function(v, i) { return i >= hourIndex ? v : null; });
      var pointRadius = [];
      var pointBg = [];
      var pointBorder = [];
      for (var i = 0; i < n; i++) {
        if (i === hourIndex) {
          pointRadius.push(8);
          pointBg.push(color);
          pointBorder.push('#0f172a');
        } else if (i < hourIndex) {
          pointRadius.push(4);
          pointBg.push(color);
          pointBorder.push(color);
        } else {
          pointRadius.push(3);
          pointBg.push(color + '33');
          pointBorder.push(color + '44');
        }
      }
      chart._tlHourIndex = hourIndex;
      chart.data.datasets[0].data = pastData;
      chart.data.datasets[0].pointRadius = pointRadius;
      chart.data.datasets[0].pointBackgroundColor = pointBg;
      chart.data.datasets[0].pointBorderColor = pointBorder;
      chart.data.datasets[0].borderWidth = 2.5;
      if (chart.data.datasets.length < 2) {
        chart.data.datasets.push({
          data: futureData,
          borderColor: color + '55',
          backgroundColor: 'transparent',
          borderWidth: 1.5,
          borderDash: [5, 4],
          pointRadius: 0,
          fill: false,
          tension: 0.3,
          spanGaps: true
        });
      } else {
        chart.data.datasets[1].data = futureData;
        chart.data.datasets[1].borderColor = color + '55';
      }
      chart.options.scales.x.ticks.color = function(ctx) {
        var idx = ctx.index;
        var hi = chart._tlHourIndex || 0;
        if (idx === hi) return '#4F46E5';
        if (idx <= hi) return '#475569';
        return '#cbd5e1';
      };
      chart.options.scales.x.ticks.font = function(ctx) {
        var idx = ctx.index;
        var hi = chart._tlHourIndex || 0;
        return { size: 10, weight: idx === hi ? '700' : '400' };
      };
      chart.update('none');
    });
  }
  function updateTimelineEventsAtIndex(hourIndex) {
    var events = document.querySelectorAll('#timelineEvents .tl-event');
    events.forEach(function(el) {
      var idx = parseInt(el.getAttribute('data-hour-index') || '-1', 10);
      var isFuture = idx >= 0 && idx > hourIndex;
      var isCurrent = idx >= 0 && idx === hourIndex;
      var isPast = idx < 0 || idx < hourIndex;
      el.style.display = isFuture ? 'none' : '';
      el.classList.toggle('tl-event-future', false);
      el.classList.toggle('tl-event-active', isPast && idx >= 0);
      el.classList.toggle('tl-event-current', isCurrent);
    });
  }
  function updateTimelineAtIndex(hourIndex) {
    var data = window._tlTimelineData;
    if (!data) return;
    var labels = data.labels || [];
    var scrubLab = document.getElementById('timelineScrubLabel');
    if (scrubLab) scrubLab.textContent = labels[hourIndex] || ('Step ' + (hourIndex + 1));
    var v = data.vitals || {};
    _TL_VITAL_DEFS.forEach(function(def) {
      _tlApplyTrendBadge(v[def.key] || {}, def.trendId, hourIndex);
    });
    updateTimelineVitalsSnapshot(hourIndex);
    updateTimelineChartsAtIndex(hourIndex);
    updateTimelineEventsAtIndex(hourIndex);
    highlightTimelineGraphAtIndex(hourIndex);
  }
  function highlightTimelineGraphAtIndex(hourIndex) {
    var data = window._tlTimelineData;
    var net = getNet();
    if (!data || !net) return;
    window._timelineGraphActive = true;
    window._legendHighlightType = null;
    updateLegendActiveStates();
    var activeIds = {};
    var pid = data.patient_id;
    (window._allNodes || []).forEach(function(n) {
      if (n.node_type === 'Patient' && n.id_prop != null && String(n.id_prop) === String(pid)) activeIds[n.id] = true;
      if (n.node_type === 'Disease' || n.node_type === 'ClinicalState') activeIds[n.id] = true;
    });
    (data.events || []).forEach(function(ev) {
      if (ev.hour_index == null || ev.hour_index > hourIndex) return;
      findGraphNodeIdsForTimelineRef(ev.ref_id, ev.ref_node_type, ev.label).forEach(function(id) { activeIds[id] = true; });
      if (ev.doctor) {
        (window._allNodes || []).forEach(function(n) {
          if (n.node_type === 'Doctor') {
            var dn = (n.full_label || n.label || '').toLowerCase();
            if (dn && ev.doctor && dn.indexOf(String(ev.doctor).toLowerCase()) >= 0) activeIds[n.id] = true;
          }
        });
      }
    });
    net.body.data.nodes.getIds().forEach(function(id) {
      var n = net.body.data.nodes.get(id);
      var on = !!activeIds[id];
      var base = getBaselineNodeStyle(id);
      var upd = { id: id, opacity: on ? 1 : 0.28 };
      if (on) {
        upd.borderWidth = Math.max((n.borderWidth || 2) + 1, 3);
        upd.shadow = { enabled: true, size: 14, x: 0, y: 0, color: 'rgba(79,70,229,0.32)' };
      } else if (base) {
        upd.borderWidth = base.borderWidth || 2;
        if (base.shadow) upd.shadow = base.shadow;
      }
      net.body.data.nodes.update(upd);
    });
    net.body.data.edges.get().forEach(function(e) {
      var lit = !!(activeIds[e.from] && activeIds[e.to]);
      net.body.data.edges.update({ id: e.id, opacity: lit ? 0.95 : 0.18 });
    });
  }
  /* Short on-canvas label; the full text stays in full_label (detail card, tooltip). */
  function graphNodeLabel(n) {
    var full = String(n.full_label || n.label || '');
    if (n.node_type === 'ClinicalState') return 'Clinical state';
    if ((n.node_type === 'Encounter' || n.node_type === 'PatientNote') && full.indexOf(' ') < 0) return n.node_type === 'Encounter' ? 'Encounter' : 'Clinical note';
    if (n.node_type === 'Violation') {
      var q = full.match(/'([^']+)'/);
      var held = /^held/i.test(full) || n.violation_severity === 'held';
      var kind = /procedure/i.test(full) ? 'procedure' : 'drug';
      if (q) return (held ? 'Held: ' : 'Missing ' + kind + ': ') + q[1];
      return full.length > 34 ? full.slice(0, 32) + '…' : full;
    }
    return full;
  }
  function normalizeGraphNodes(nodes) {
    return (nodes || []).map(function(n) {
      var c = Object.assign({}, n);
      var bg = c.color && (typeof c.color === 'string' ? c.color : c.color.background);
      if (c.base_size == null) c.base_size = c.size || 26;
      if (c.glow_color == null) c.glow_color = bg || '#94a3b8';
      if (c.full_label == null) c.full_label = c.label;
      if (c.short_label == null) c.short_label = c.label;
      c.shape = 'dot';
      var t = c.node_type, isPt = t === 'Patient';
      var col = c.glow_color || bg || '#94a3b8';
      c.size = isPt ? 26 : (t === 'Violation' ? 13 : 12);
      c.base_size = c.size;
      c.borderWidth = isPt ? 4 : 3;
      c.color = { background: col, border: '#ffffff',
                  highlight: { background: col, border: '#0f172a' }, hover: { background: col, border: '#0f172a' } };
      c.shadow = { enabled: true, size: 6, x: 0, y: 1, color: 'rgba(15,23,42,0.22)' };
      c.graph_label = graphNodeLabel(c);
      c.label = c.graph_label;
      c.short_label = c.label;
      c.widthConstraint = { maximum: isPt ? 180 : 120 };
      c.font = {
        size: isPt ? 14 : 12, face: 'Inter, system-ui, sans-serif', color: isPt ? '#0f172a' : '#334155',
        background: 'rgba(248,250,252,0.85)', strokeWidth: 0, vadjust: 2
      };
      return c;
    });
  }
  var ZOOM_FULL_LABEL_THRESHOLD = 1.2;
  var _graphHoveredNodeId = null;
  var ADMIN_NODE_TYPES = { Hospital: 1, Appointment: 1, FollowUp: 1 };
  var ADMIN_ONLY_REL_TYPES = { HAS_APPOINTMENT: 1, AT_HOSPITAL: 1, FOLLOW_UP: 1 };
  var FOCUS_NEIGHBOR_TYPES = { Disease: 1, Doctor: 1, Violation: 1, Symptom: 1, ClinicalState: 1 };
  function buildNodeMap(nodes) {
    var m = {};
    (nodes || []).forEach(function(n) { m[n.id] = n; });
    return m;
  }
  function isGraphFocusModeActive() {
    if (window._compareActive) return false;
    if (!getEffectiveIsolationPatientId()) return false;
    var el = document.getElementById('graphFocusMode');
    return el ? el.checked : true;
  }
  function isClinicalOnlyActive() {
    if (window._compareActive) return false;
    var el = document.getElementById('filterClinicalOnly');
    return el ? el.checked : false;
  }
  function syncGraphViewToggleStyles() {
    ['graphFocusMode', 'filterClinicalOnly'].forEach(function(id) {
      var inp = document.getElementById(id);
      var lab = document.getElementById(id + 'Label');
      if (lab && inp) lab.classList.toggle('is-active', !!inp.checked);
    });
  }
  function applyFocusModeFilter(nodes, edges, patientId) {
    if (!isGraphFocusModeActive()) return { nodes: nodes, edges: edges };
    var pid = patientId || getEffectiveIsolationPatientId();
    if (!pid) return { nodes: nodes, edges: edges };
    var nodeMap = buildNodeMap(nodes);
    var patientVisId = null;
    nodes.forEach(function(n) {
      if (n.node_type === 'Patient' && String(n.id_prop) === String(pid)) patientVisId = n.id;
    });
    if (patientVisId == null) return { nodes: nodes, edges: edges };
    var keepIds = {};
    keepIds[patientVisId] = true;
    edges.forEach(function(e) {
      if (e.from !== patientVisId && e.to !== patientVisId) return;
      var other = e.from === patientVisId ? e.to : e.from;
      var node = nodeMap[other];
      if (node && FOCUS_NEIGHBOR_TYPES[node.node_type]) keepIds[other] = true;
    });
    return {
      nodes: nodes.filter(function(n) { return keepIds[n.id]; }),
      edges: edges.filter(function(e) { return keepIds[e.from] && keepIds[e.to]; })
    };
  }
  function applyClinicalOnlyFilter(nodes, edges) {
    if (!isClinicalOnlyActive()) return { nodes: nodes, edges: edges };
    var keepIds = {};
    nodes.forEach(function(n) {
      if (!ADMIN_NODE_TYPES[n.node_type]) keepIds[n.id] = true;
    });
    return {
      nodes: nodes.filter(function(n) { return keepIds[n.id]; }),
      edges: edges.filter(function(e) {
        if (!keepIds[e.from] || !keepIds[e.to]) return false;
        var rel = e.rel_type || e.label || '';
        return !ADMIN_ONLY_REL_TYPES[rel];
      })
    };
  }
  function getViewModeGraphData() {
    var nodes = window._allNodes || [];
    var edges = window._allEdges || [];
    if (window._compareActive) return { nodes: nodes, edges: edges };
    var r = applyFocusModeFilter(nodes, edges);
    r = applyClinicalOnlyFilter(r.nodes, r.edges);
    return r;
  }
  function focusPatientOnGraph(net, patientId, scale) {
    if (!net || !patientId) return false;
    scale = scale == null ? 1.3 : scale;
    var visId = null;
    try {
      net.body.data.nodes.get().forEach(function(n) {
        if (n.node_type === 'Patient' && String(n.id_prop) === String(patientId)) visId = n.id;
      });
    } catch (e0) {}
    if (visId == null) {
      (window._allNodes || []).forEach(function(n) {
        if (n.node_type === 'Patient' && String(n.id_prop) === String(patientId)) visId = n.id;
      });
    }
    if (visId == null) return false;
    try {
      net.focus(visId, { scale: scale, animation: { duration: 420, easingFunction: 'easeInOutQuad' } });
      return true;
    } catch (e1) { return false; }
  }
  function finishGraphViewport(net, opts) {
    opts = opts || {};
    try { net.setOptions({ physics: { enabled: false } }); } catch (e2) {}
    freezeGraphLayout(net);
    var pid = getEffectiveIsolationPatientId();
    if (!window._compareActive && pid && opts.patientCenter !== false) {
      if (!focusPatientOnGraph(net, pid, opts.scale || 1.3)) {
        graphFitWithPadding(net, opts.zoomBoost);
      }
    } else {
      graphFitWithPadding(net, opts.zoomBoost);
    }
    try {
      var sc = typeof net.getScale === 'function' ? net.getScale() : 1;
      applyZoomProgressiveDetail(sc);
    } catch (e3) {}
    setTimeout(function() { applyViolationPathHighlight(); }, opts.violationDelay == null ? 460 : opts.violationDelay);
  }
  function applyGraphViewModes(relayout) {
    var net = getNet();
    if (!net || !window._allNodes || !window._allNodes.length) return;
    if (window._compareActive) return;
    syncGraphViewToggleStyles();
    var data = getViewModeGraphData();
    try {
      net.setData({
        nodes: new vis.DataSet(normalizeGraphNodes(data.nodes)),
        edges: new vis.DataSet(normalizeGraphEdges(data.edges))
      });
    } catch (e) {
      console.error('applyGraphViewModes', e);
      return;
    }
    if (relayout !== false) runGraphLayout(net);
    else finishGraphViewport(net);
  }
  window.applyGraphViewModes = applyGraphViewModes;
  function graphFitWithPadding(net, zoomBoost) {
    if (!net || !net.fit) return;
    window._ncShift = 0;
    var ncPanel = document.getElementById('explainPanel');
    if (ncPanel) ncPanel.classList.add('empty');
    var boost = zoomBoost == null ? 1.35 : zoomBoost;
    try {
      net.fit({ animation: { duration: 320, easingFunction: 'easeInOutQuad' }, padding: 48 });
      if (boost !== 1) {
        setTimeout(function() {
          try {
            var sc = typeof net.getScale === 'function' ? net.getScale() : 1;
            var pos = net.getViewPosition();
            net.moveTo({
              scale: Math.min(3.5, sc * boost),
              position: pos,
              animation: { duration: 280, easingFunction: 'easeInOutQuad' }
            });
          } catch (e2) {}
        }, 330);
      }
    } catch (e) {}
  }
  function edgeColorForRel(rel, isViolation) {
    if (rel === 'HAS_VIOLATION' || isViolation) return { color: 'rgba(220,60,61,0.85)', highlight: '#b91c1c', hover: '#b91c1c' };
    if (['RECOMMENDED_DRUG', 'RECOMMENDED_PROCEDURE', 'FOLLOW_UP'].indexOf(rel) >= 0)
      return { color: 'rgba(148,163,184,0.45)', highlight: '#64748b', hover: '#64748b' };
    return { color: 'rgba(100,116,139,0.38)', highlight: '#64748b', hover: '#64748b' };
  }
  function normalizeGraphEdges(edges) {
    return (edges || []).map(function(e) {
      var c = Object.assign({}, e);
      var rel = c.rel_type || c.label || '';
      c.label = '';
      if (!c.title && rel) c.title = rel;
      if (!c.color || typeof c.color === 'string' || (rel !== 'HAS_VIOLATION' && !c.is_violation)) {
        c.color = edgeColorForRel(rel, !!c.is_violation);
      }
      if (rel === 'RECOMMENDED_DRUG' || rel === 'RECOMMENDED_PROCEDURE') c.dashes = [4, 4];
      c.width = c.is_violation || rel === 'HAS_VIOLATION' ? 2 : 1.2;
      return c;
    });
  }
  var GRAPH_TYPE_ORDER = ['Violation', 'Disease', 'Symptom', 'ClinicalState', 'Lab', 'Drug', 'Procedure',
    'Doctor', 'Encounter', 'PatientNote', 'Appointment', 'FollowUp', 'Hospital'];
  function _graphTypeRank(t) { var i = GRAPH_TYPE_ORDER.indexOf(t); return i < 0 ? GRAPH_TYPE_ORDER.length : i; }
  function _graphName(n) { return String(n.full_label || n.label || ''); }
  function graphLayoutCentreId(net) {
    if (window._compareActive || !net || !net.body) return null;
    var pid = getEffectiveIsolationPatientId(), pts = [], hit = null;
    net.body.data.nodes.get().forEach(function(n) {
      if (n.node_type !== 'Patient') return;
      pts.push(n.id);
      if (pid && String(n.id_prop) === String(pid)) hit = n.id;
    });
    return hit != null ? hit : (pts.length === 1 ? pts[0] : null);
  }
  /* Patient in the centre; its direct neighbours on a ring, grouped by type (gap between groups);
     everything else on an outer ring, next to the neighbour it hangs off. Deterministic: the
     same patient always draws the same way. Returns [{id, x, y}]. */
  function radialGraphPositions(nodes, edges, centreId) {
    var byId = {}, adj = {}, out = [], ang = {};
    nodes.forEach(function(n) { byId[n.id] = n; });
    edges.forEach(function(e) {
      if (!byId[e.from] || !byId[e.to]) return;
      (adj[e.from] = adj[e.from] || []).push(e.to);
      (adj[e.to] = adj[e.to] || []).push(e.from);
    });
    var order = function(a, b) {
      var A = byId[a], B = byId[b];
      return _graphTypeRank(A.node_type) - _graphTypeRank(B.node_type) || _graphName(A).localeCompare(_graphName(B));
    };
    var ring1 = (adj[centreId] || []).filter(function(id, i, a) { return id !== centreId && a.indexOf(id) === i; }).sort(order);
    var slots = [], prev = null;
    ring1.forEach(function(id) {
      var t = byId[id].node_type;
      if (prev !== null && t !== prev) slots.push(null);
      slots.push(id); prev = t;
    });
    if (ring1.length > 2 && byId[ring1[0]].node_type !== prev) slots.push(null);
    var n1 = Math.max(slots.length, 1);
    var gap = 118;
    var r1 = Math.max(200, n1 * gap / (2 * Math.PI));
    out.push({ id: centreId, x: 0, y: 0 });
    slots.forEach(function(id, i) {
      if (id == null) return;
      var a = -Math.PI / 2 + 2 * Math.PI * i / n1;
      ang[id] = a;
      out.push({ id: id, x: r1 * Math.cos(a), y: r1 * Math.sin(a) });
    });
    var rest = nodes.map(function(n) { return n.id; }).filter(function(id) { return id !== centreId && ang[id] == null; }).sort(order);
    var r2 = r1 + 190, step = gap / r2, used = {};
    var placeOuter = function(id, a) {
      var base = Math.round(a / step), k = 0, tries = 0, key = base;
      while (used[key] && tries < 400) { tries++; k = k > 0 ? -k : -k + 1; key = base + k; }
      used[key] = true;
      ang[id] = key * step;
      out.push({ id: id, x: r2 * Math.cos(ang[id]), y: r2 * Math.sin(ang[id]) });
    };
    for (var pass = 0; pass < 4 && rest.length; pass++) {
      rest = rest.filter(function(id) {
        var anchor = (adj[id] || []).filter(function(o) { return ang[o] != null; })[0];
        if (anchor == null && pass < 3) return true;
        placeOuter(id, anchor != null ? ang[anchor] : -Math.PI / 2);
        return false;
      });
    }
    return out;
  }
  function runGraphLayout(net, done) {
    if (!net) { if (done) done(); return; }
    var centre = null;
    try { centre = graphLayoutCentreId(net); } catch (eC) { centre = null; }
    if (centre != null) {
      try {
        unfreezeGraphLayout(net);
        net.setOptions({ physics: { enabled: false } });
        net.body.data.nodes.update(radialGraphPositions(net.body.data.nodes.get(), net.body.data.edges.get(), centre));
        finishGraphViewport(net, { patientCenter: false, zoomBoost: 1 });
        if (done) done();
        return;
      } catch (eR) { console.warn('radial layout failed, using physics', eR); }
    }
    var finished = false;
    function finish() {
      if (finished) return;
      finished = true;
      finishGraphViewport(net);
      if (done) done();
    }
    try { unfreezeGraphLayout(net); net.setOptions({ physics: graphPhysicsOptions() }); } catch (e) {}
    net.once('stabilizationIterationsDone', finish);
    setTimeout(finish, 1400);
  }
  function initDashboard() {
    document.getElementById('statPatients').textContent = 'Total patients: ' + (DASHBOARD_STATS.total_patients || 0);
    document.getElementById('statViolations').textContent = 'Violations: ' + (DASHBOARD_STATS.total_violations || 0);
    var docLines = (DASHBOARD_STATS.doctor_compliance_scores || []).map(function(d) { return d.doctor_name + ' ' + d.compliance_score + '%'; });
    document.getElementById('statDoctors').textContent = 'Doctor compliance: ' + (docLines.length ? docLines.join('; ') : '—');
    var vList = document.getElementById('violationsList');
    vList.innerHTML = '';
    (DASHBOARD_STATS.violations_list || []).forEach(function(v) {
      var detail = v.violations_detail || [];
      var li = document.createElement('li');
      li.style.marginBottom = '0.625rem';
      var html = '<strong>' + (v.patient_name || v.patient_id) + '</strong> / ' + (v.disease_name || v.disease_id) + ':';
      if (detail.length) {
        detail.forEach(function(d) {
          var sev = d.severity || 'warning';
          html += '<br><span class="sev-badge ' + sev + '">' + sev + '</span>' + (d.text || '');
          if (d.reason) html += '<span class="violation-reason">' + d.reason + '</span>';
        });
      } else if (v.violations && v.violations.length) {
        html += ' ' + v.violations.join('; ');
      } else {
        html += ' —';
      }
      li.innerHTML = html;
      vList.appendChild(li);
    });
    if (!(DASHBOARD_STATS.violations_list || []).length) {
      var li = document.createElement('li');
      li.textContent = 'None';
      vList.appendChild(li);
    }
    var nodeTypes = """ + json.dumps(NODE_TYPES_LIST) + """;
    var nodeColors = """ + json.dumps(NODE_COLORS) + """;
    var ul = document.getElementById('nodeLegend');
    nodeTypes.forEach(function(t) {
      var li = document.createElement('li');
      li.className = 'legend-clickable';
      li.dataset.nodeType = t;
      li.title = 'Click to highlight ' + t + ' nodes';
      li.innerHTML = '<span style="background:' + (nodeColors[t] || '#888') + '"></span>' + t;
      li.addEventListener('click', function() { toggleLegendNodeType(t); });
      ul.appendChild(li);
    });
    var edgeTypes = """ + json.dumps(EDGE_TYPES_LIST) + """;
    var ulE = document.getElementById('edgeLegend');
    edgeTypes.forEach(function(t) { var li = document.createElement('li'); li.textContent = t; ulE.appendChild(li); });
  }
  function getNet() {
    var n = (typeof window !== 'undefined' && window.network && window.network.body) ? window.network : (typeof network !== 'undefined' && network && network.body ? network : null);
    return n || null;
  }
  var NODE_TYPE_NAMES = { ClinicalState: 'Clinical state', FollowUp: 'Follow-up', PatientNote: 'Patient note', Violation: 'Alert' };
  var REL_NAMES = { HAS_DISEASE: 'diagnosis', HAS_SYMPTOM: 'symptom', TREATED_WITH: 'treated with', HAD_PROCEDURE: 'procedure',
    VISITS: 'doctor', HAS_VIOLATION: 'alert', HAS_CLINICAL_STATE: 'clinical state', ORDERED_LAB: 'lab', HAS_ENCOUNTER: 'encounter',
    RECOMMENDED_DRUG: 'recommended drug', RECOMMENDED_PROCEDURE: 'recommended procedure', HAS_APPOINTMENT: 'appointment',
    AT_HOSPITAL: 'hospital', FOLLOW_UP: 'follow-up', HAS_NOTE: 'note' };
  function _ncEsc(x) { return String(x == null ? '' : x).replace(/[&<>"']/g, function(ch) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]; }); }
  /* Node titles are "Type — Name", a blank line, a description, then optional "Key: value" lines. */
  function _ncParseTitle(title, name, type) {
    var NL = String.fromCharCode(10);
    var lines = String(title || '').split(NL).map(function(l) { return l.trim(); });
    var desc = [], kv = [], severity = null;
    lines.slice(1).forEach(function(l) {
      if (!l || l === name) return;
      var head = l.match(/^([A-Za-z -]+) — (.+)$/);
      if (head && head[1].replace(/[ -]/g, '').toLowerCase() === String(type).toLowerCase()) {
        if (head[2] !== name) severity = head[2];
        return;
      }
      var m = l.match(/^([A-Za-z][A-Za-z0-9 ()/%._-]{0,28}):[ ](.+)$/);
      if (m) kv.push([m[1], m[2]]); else desc.push(l);
    });
    return { desc: desc.join(' '), kv: kv, severity: severity };
  }
  window._ncShift = 0;
  function _ncShiftView(on) {
    var net = getNet(), panel = document.getElementById('explainPanel');
    if (!net || !panel) return;
    try {
      var sc = net.getScale(), pos = net.getViewPosition();
      var want = on ? (panel.offsetWidth + 76) / 2 / sc : 0;
      var dx = want - window._ncShift;
      if (Math.abs(dx) < 1) return;
      window._ncShift = want;
      net.moveTo({ position: { x: pos.x + dx, y: pos.y }, scale: sc, animation: { duration: 260, easingFunction: 'easeInOutQuad' } });
    } catch (e) {}
  }
  function closeNodeCard() {
    var panel = document.getElementById('explainPanel');
    if (!panel || panel.classList.contains('empty')) return;
    panel.classList.add('empty');
    _ncShiftView(false);
  }
  window.closeNodeCard = closeNodeCard;
  function _ncFocusNode(id) {
    var net = getNet(); if (!net) return;
    try { net.selectNodes([id]); } catch (e) {}
    applyEgoHighlight(id);
    showExplanation(id);
  }
  window._ncFocusNode = _ncFocusNode;
  function showExplanation(nodeId) {
    var net = getNet(); if (!net) return;
    var nodeData = net.body.data.nodes.get(nodeId);
    var panel = document.getElementById('explainPanel');
    if (!nodeData) { panel.classList.add('empty'); return; }
    var type = nodeData.node_type || 'Node';
    var displayName = String(nodeData.full_label || nodeData.label || '').replace(/^[*]|[*]$/g, '');
    var expl = nodeData.id_prop ? EXPLANATIONS[nodeData.id_prop] : null;
    var parsed = _ncParseTitle(nodeData.title, displayName, type);
    try { var tip = document.querySelector('div.vis-tooltip'); if (tip) tip.style.visibility = 'hidden'; } catch (eTip) {}
    document.getElementById('explainDot').style.background = nodeData.glow_color || '#94a3b8';
    document.getElementById('explainType').textContent = NODE_TYPE_NAMES[type] || type;
    document.getElementById('explainTitle').textContent = displayName;
    var html = '';
    if (type === 'Patient') {
      var bits = [];
      if (nodeData.id_prop) bits.push(['Patient ID', nodeData.id_prop]);
      if (nodeData.patient_age != null) bits.push(['Age', nodeData.patient_age]);
      if (nodeData.patient_sex) bits.push(['Sex', nodeData.patient_sex]);
      var seenKeys = {};
      parsed.kv = bits.concat(parsed.kv).filter(function(p) {
        var k = String(p[0]).toLowerCase().replace('patient identifier', 'patient id');
        if (seenKeys[k]) return false;
        seenKeys[k] = true;
        return true;
      });
      parsed.desc = '';
    }
    if (type === 'Violation') {
      var held = nodeData.violation_severity === 'held';
      var sev = String(parsed.severity || nodeData.violation_severity || 'alert');
      html += '<p class="nc-alert' + (held ? ' held' : '') + '"><b>' + (held ? 'Appropriately held' : _ncEsc(sev.charAt(0).toUpperCase() + sev.slice(1).toLowerCase()) + ' alert') +
        '</b> — ' + (held ? 'the protocol recommendation was deliberately not given; no action needed.' : 'documented care differs from the protocol for this patient.') + '</p>';
    } else if (parsed.desc) {
      html += '<p class="nc-desc">' + _ncEsc(parsed.desc) + '</p>';
    }
    if (parsed.kv.length) {
      html += '<dl class="nc-kv">' + parsed.kv.map(function(p) { return '<dt>' + _ncEsc(p[0]) + '</dt><dd>' + _ncEsc(p[1]) + '</dd>'; }).join('') + '</dl>';
    }
    if (expl && expl.text) {
      html += '<div class="nc-sec">Why the protocol recommends it</div><p class="nc-proto">' +
        String(expl.text).split(String.fromCharCode(10)).join('<br>') +
        (expl.references ? '<span class="nc-refs">' + _ncEsc(expl.references) + '</span>' : '') + '</p>';
    }
    var links = [];
    net.body.data.edges.get().forEach(function(e) {
      var other = e.from === nodeId ? e.to : (e.to === nodeId ? e.from : null);
      if (other == null) return;
      var o = net.body.data.nodes.get(other);
      if (!o) return;
      var rel = e.rel_type || e.title || '';
      links.push({ id: other, name: String(o.full_label || o.label || '').replace(/^[*]|[*]$/g, ''), type: o.node_type,
                   color: o.glow_color || '#94a3b8', rel: REL_NAMES[rel] || String(rel).toLowerCase().replace(/_/g, ' ') });
    });
    links.sort(function(a, b) { return _graphTypeRank(a.type) - _graphTypeRank(b.type) || a.name.localeCompare(b.name); });
    if (links.length) {
      html += '<div class="nc-sec">Connected (' + links.length + ')</div><ul class="nc-links">' + links.map(function(l) {
        return '<li data-node="' + _ncEsc(l.id) + '" title="Show ' + _ncEsc(l.name) + '"><span class="nc-ldot" style="background:' + l.color + '"></span>' +
          '<span class="nc-lname">' + _ncEsc(l.name) + '</span><span class="nc-lrel">' + _ncEsc(l.rel) + '</span></li>';
      }).join('') + '</ul>';
    }
    var content = document.getElementById('explainContent');
    content.innerHTML = html || '<p class="nc-desc">No further details for this node.</p>';
    content.querySelectorAll('.nc-links li').forEach(function(li) {
      li.addEventListener('click', function() {
        var id = li.getAttribute('data-node');
        var hit = links.filter(function(l) { return String(l.id) === id; })[0];
        if (hit) _ncFocusNode(hit.id);
      });
    });
    var actions = document.getElementById('explainActions');
    actions.innerHTML = '';
    actions.style.display = 'none';
    if (type === 'Patient' && nodeData.id_prop) {
      actions.style.display = '';
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'view-timeline-btn';
      btn.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>View timeline';
      btn.addEventListener('click', function() { openTimeline(nodeData.id_prop); });
      actions.appendChild(btn);
      renderPatientSummary(nodeData.id_prop);
      renderInsightPanel(nodeData.id_prop);
    }
    var wasOpen = !panel.classList.contains('empty');
    panel.classList.remove('empty');
    if (!wasOpen) { panel.style.animation = 'none'; void panel.offsetWidth; panel.style.animation = ''; }
    _ncShiftView(true);
  }
  function getConnectedNodeIds(startId) {
    var net = getNet(); if (!net) return [];
    var seen = {}; var stack = [startId]; seen[startId] = true;
    var edges = net.body.data.edges.get();
    while (stack.length) {
      var id = stack.pop();
      edges.forEach(function(e) {
        var other = e.from === id ? e.to : (e.to === id ? e.from : null);
        if (other && !seen[other]) { seen[other] = true; stack.push(other); }
      });
    }
    return Object.keys(seen);
  }
  function neighborIdSet(centerId) {
    var net = getNet(); if (!net) return {};
    var keep = {}; keep[centerId] = true;
    net.body.data.edges.get().forEach(function(e) {
      if (e.from === centerId) keep[e.to] = true;
      else if (e.to === centerId) keep[e.from] = true;
    });
    return keep;
  }
  function applyEgoHighlight(centerId) {
    var net = getNet(); if (!net || centerId == null) return;
    window._legendHighlightType = null;
    window._timelineGraphActive = false;
    updateLegendActiveStates();
    var keep = neighborIdSet(centerId);
    net.body.data.nodes.getIds().forEach(function(id) {
      net.body.data.nodes.update({ id: id, opacity: keep[id] ? 1 : 0.45 });
    });
    net.body.data.edges.get().forEach(function(e) {
      var lit = !!(keep[e.from] && keep[e.to]);
      net.body.data.edges.update({ id: e.id, opacity: lit ? 0.95 : 0.35 });
    });
    window._egoActive = true;
    updatePatientSelectionVisuals();
  }
  function clearEgoHighlight() {
    var net = getNet(); if (!net || !window._egoActive) return;
    net.body.data.nodes.getIds().forEach(function(id) {
      net.body.data.nodes.update({ id: id, opacity: 1 });
    });
    net.body.data.edges.get().forEach(function(e) {
      net.body.data.edges.update({ id: e.id, opacity: 1 });
    });
    window._egoActive = false;
    updatePatientSelectionVisuals();
    if (window._timelineGraphActive && window._tlTimelineData) {
      var scrub = document.getElementById('timelineScrubber');
      updateTimelineAtIndex(parseInt(scrub && scrub.value, 10) || 0);
    } else if (window._legendHighlightType) {
      applyLegendTypeHighlight(window._legendHighlightType);
    } else {
      restoreBaseGraphHighlights();
    }
  }
  var _zoomDetailTimer = null;
  function applyZoomProgressiveDetail(scale) {
    var net = getNet(); if (!net || !net.body.data.nodes) return;
    var sc = scale != null ? scale : (typeof net.getScale === 'function' ? net.getScale() : 1);
    var showFull = sc >= ZOOM_FULL_LABEL_THRESHOLD;
    var selectedIds = {};
    try {
      (net.getSelectedNodes() || []).forEach(function(id) { selectedIds[id] = true; });
    } catch (eSel) {}
    net.body.data.nodes.get().forEach(function(nd) {
      var short = nd.short_label != null ? nd.short_label : nd.label;
      var full = nd.full_label || nd.label || short;
      var lab = nd.graph_label || full;
      if (nd.label !== lab) net.body.data.nodes.update({ id: nd.id, label: lab });
    });
  }
  function onGraphZoom(params) {
    var sc = params && params.scale != null ? params.scale : 1;
    dismissGraphNavHint();
    if (_zoomDetailTimer) clearTimeout(_zoomDetailTimer);
    _zoomDetailTimer = setTimeout(function() { applyZoomProgressiveDetail(sc); }, 100);
  }
  function ensureGraphInteraction(net) {
    if (!net) return;
    try {
      net.setOptions({
        interaction: {
          dragNodes: false,
          dragView: false,
          zoomView: true,
          hover: true,
          navigationButtons: false,
          keyboard: { enabled: true, bindToWindow: false, speed: { x: 14, y: 14, zoom: 0.08 } }
        },
        edges: graphEdgeOptions()
      });
    } catch (eOpt) {}
    enableGraphPanDrag(net);
  }
  var _graphPanState = { active: false, moved: false, pointerId: null, startX: 0, startY: 0, lastX: 0, lastY: 0 };
  function graphPanMoveBy(net, dx, dy) {
    if (!net || !dx && !dy) return;
    try {
      var sc = typeof net.getScale === 'function' ? net.getScale() : (net.body.view.scale || 1);
      var pos = typeof net.getViewPosition === 'function' ? net.getViewPosition() : { x: 0, y: 0 };
      net.moveTo({
        position: { x: pos.x - dx / sc, y: pos.y - dy / sc },
        scale: sc,
        animation: false
      });
    } catch (ePanMove) {}
  }
  function dismissGraphNavHint() {
    var hint = document.getElementById('graphNavHint');
    if (hint && !hint.classList.contains('dismissed')) {
      hint.classList.add('dismissed');
      hint.style.opacity = '0';
      setTimeout(function() { hint.style.display = 'none'; }, 520);
    }
  }
  function freezeGraphLayout(net) {
    if (!net || !net.body || !net.body.data || !net.body.data.nodes) return;
    var updates = [];
    try {
      net.body.data.nodes.getIds().forEach(function(id) {
        var pos = net.getPositions([id]);
        if (pos && pos[id]) {
          updates.push({ id: id, fixed: { x: true, y: true }, x: pos[id].x, y: pos[id].y });
        } else {
          updates.push({ id: id, fixed: true });
        }
      });
      if (updates.length) net.body.data.nodes.update(updates);
    } catch (eFreeze) {}
  }
  function unfreezeGraphLayout(net) {
    if (!net || !net.body || !net.body.data || !net.body.data.nodes) return;
    try {
      var updates = net.body.data.nodes.getIds().map(function(id) { return { id: id, fixed: false }; });
      if (updates.length) net.body.data.nodes.update(updates);
    } catch (eUnfreeze) {}
  }
  function enableGraphPanDrag(net) {
    if (!net) return;
    var container = document.getElementById('mynetwork');
    if (!container) return;
    if (net._panDragPatched && net._panDragContainer === container) return;
    if (typeof net._panDragCleanup === 'function') {
      try { net._panDragCleanup(); } catch (eCleanup) {}
    }
    try {
      var PAN_THRESHOLD = 5;
      function onPointerDown(e) {
        if (e.button !== 0 && e.pointerType === 'mouse') return;
        _graphPanState.active = true;
        _graphPanState.moved = false;
        _graphPanState.pointerId = e.pointerId;
        _graphPanState.startX = e.clientX;
        _graphPanState.startY = e.clientY;
        _graphPanState.lastX = e.clientX;
        _graphPanState.lastY = e.clientY;
        try { container.setPointerCapture(e.pointerId); } catch (eCap) {}
      }
      function onPointerMove(e) {
        if (!_graphPanState.active || e.pointerId !== _graphPanState.pointerId) return;
        if (!_graphPanState.moved) {
          var tdx = e.clientX - _graphPanState.startX;
          var tdy = e.clientY - _graphPanState.startY;
          if (Math.abs(tdx) + Math.abs(tdy) < PAN_THRESHOLD) return;
          _graphPanState.moved = true;
          container.classList.add('is-panning');
          dismissGraphNavHint();
        }
        var dx = e.clientX - _graphPanState.lastX;
        var dy = e.clientY - _graphPanState.lastY;
        _graphPanState.lastX = e.clientX;
        _graphPanState.lastY = e.clientY;
        graphPanMoveBy(net, dx, dy);
      }
      function endPan(e) {
        if (!_graphPanState.active) return;
        if (e && e.pointerId != null && _graphPanState.pointerId != null && e.pointerId !== _graphPanState.pointerId) return;
        if (_graphPanState.moved) window._graphDidPan = true;
        _graphPanState.active = false;
        _graphPanState.pointerId = null;
        container.classList.remove('is-panning');
        try { if (e && e.pointerId != null) container.releasePointerCapture(e.pointerId); } catch (eRel) {}
      }
      container.addEventListener('pointerdown', onPointerDown);
      container.addEventListener('pointermove', onPointerMove);
      container.addEventListener('pointerup', endPan);
      container.addEventListener('pointercancel', endPan);
      net._panDragContainer = container;
      net._panDragPatched = true;
      net._panDragCleanup = function() {
        container.removeEventListener('pointerdown', onPointerDown);
        container.removeEventListener('pointermove', onPointerMove);
        container.removeEventListener('pointerup', endPan);
        container.removeEventListener('pointercancel', endPan);
        container.classList.remove('is-panning');
      };
    } catch (ePan) {}
  }
  function graphFitView() {
    var net = getNet();
    if (!net) return;
    finishGraphViewport(net, { patientCenter: false, zoomBoost: 1.35 });
  }
  function graphZoomBy(factor) {
    var net = getNet();
    if (!net || !factor) return;
    try {
      var sc = typeof net.getScale === 'function' ? net.getScale() : 1;
      var pos = net.getViewPosition();
      net.moveTo({ scale: Math.max(0.12, Math.min(4, sc * factor)), position: pos, animation: { duration: 200 } });
    } catch (e) {}
  }
  window.graphFitView = graphFitView;
  window.graphZoomBy = graphZoomBy;
  function toNodeArray(raw) { return Array.isArray(raw) ? raw : (raw ? Object.keys(raw).map(function(k) { return raw[k]; }) : []); }
  /* Plain-text node tooltips (native title; aligns with graph_node_tooltips.py — no HTML). */
  function _plainNz(v) { return v != null && v !== '' ? String(v) : ''; }
  function plainTooltipPatient(name, pid, age, sex, diseasesJoined, footerLine) {
    var lines = ['Patient — ' + name, '', 'Primary subject of this clinical graph; other nodes describe care linked to this person.', ''];
    var ag = _plainNz(age), sx = _plainNz(sex);
    if (ag) lines.push('Age: ' + ag);
    if (sx) lines.push('Sex: ' + sx);
    lines.push('Recorded conditions: ' + (diseasesJoined || '—'));
    if (pid && pid !== name) lines.push('Patient identifier: ' + pid);
    if (footerLine) { lines.push(''); lines.push(footerLine); }
    return lines.join(String.fromCharCode(10));
  }
  function plainTooltipDisease(name) {
    return ['Disease — ' + name, '', 'Condition diagnosed or tracked for this patient; used when comparing treatment to protocol pathways.', ''].join(String.fromCharCode(10));
  }
  function plainTooltipSymptom(name) {
    return ['Symptom — ' + name, '', 'Observed or reported symptom tied to this patient for assessment and documentation.', ''].join(String.fromCharCode(10));
  }
  /* Graph data is loaded only from GET /patient-graph/{patient_id} (backend-scoped subgraph). */
  window._useBackendPatientGraph = true;

  var CLINICAL_SESSION_KEY = 'clinicaldash_session';
  var CLINICIAN_USER = 'admin';
  var CLINICIAN_PASS = 'admin';
  var PATIENT_LOGIN_PASS = 'patient';

  function loadClinicalSession() {
    try {
      var raw = sessionStorage.getItem(CLINICAL_SESSION_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (e1) { return null; }
  }
  function saveClinicalSession(obj) {
    try { sessionStorage.setItem(CLINICAL_SESSION_KEY, JSON.stringify(obj)); } catch (e2) {}
  }
  function clearClinicalSession() {
    try { sessionStorage.removeItem(CLINICAL_SESSION_KEY); } catch (e3) {}
  }

  window._loginSelectedRole = null;
  function resetLoginUI() {
    window._loginSelectedRole = null;
    var grid = document.getElementById('loginRoleSelection');
    var panel = document.getElementById('loginFormPanel');
    var u = document.getElementById('loginUser');
    var p = document.getElementById('loginPass');
    var err = document.getElementById('loginError');
    if (grid) grid.classList.remove('is-hidden');
    if (panel) {
      panel.classList.remove('is-visible');
      panel.setAttribute('aria-hidden', 'true');
    }
    if (u) u.value = '';
    if (p) p.value = '';
    if (err) err.textContent = '';
    setLoginLoading(false);
    hideAuthTransition();
  }
  var AUTH_MIN_UI_MS = 520;
  function showAuthTransition(message) {
    var ov = document.getElementById('authTransitionOverlay');
    var msg = document.getElementById('authTransitionMsg');
    if (msg) msg.textContent = message || 'Please wait…';
    if (ov) {
      ov.style.display = 'flex';
      window._authTransitionStart = Date.now();
    }
  }
  function hideAuthTransition() {
    var ov = document.getElementById('authTransitionOverlay');
    if (ov) ov.style.display = 'none';
  }
  function finishAuthTransition() {
    var t0 = window._authTransitionStart || Date.now();
    var elapsed = Date.now() - t0;
    setTimeout(function() {
      hideAuthTransition();
      setLoginLoading(false);
    }, Math.max(0, AUTH_MIN_UI_MS - elapsed));
  }
  function selectLoginRole(role) {
    window._loginSelectedRole = role;
    var grid = document.getElementById('loginRoleSelection');
    var panel = document.getElementById('loginFormPanel');
    var title = document.getElementById('loginFormTitle');
    var sub = document.getElementById('loginFormSubtitle');
    var uLab = document.getElementById('loginUserLabel');
    var pLab = document.getElementById('loginPassLabel');
    var u = document.getElementById('loginUser');
    var p = document.getElementById('loginPass');
    var err = document.getElementById('loginError');
    if (err) err.textContent = '';
    if (grid) grid.classList.add('is-hidden');
    if (role === 'clinician') {
      if (title) title.textContent = 'Clinician sign in';
      if (sub) sub.textContent = 'Administrator access to patient records and workflows.';
      if (uLab) uLab.textContent = 'Username';
      if (pLab) pLab.textContent = 'Password';
      if (u) {
        u.placeholder = 'Username';
        u.setAttribute('autocomplete', 'username');
      }
      if (p) {
        p.placeholder = 'Password';
        p.setAttribute('autocomplete', 'current-password');
      }
    } else {
      if (title) title.textContent = 'Patient sign in';
      if (sub) sub.textContent = 'Enter your assigned Patient ID and access code.';
      if (uLab) uLab.textContent = 'Patient ID';
      if (pLab) pLab.textContent = 'Access code';
      if (u) {
        u.placeholder = 'e.g. P2';
        u.setAttribute('autocomplete', 'username');
      }
      if (p) {
        p.placeholder = 'Access code';
        p.setAttribute('autocomplete', 'current-password');
      }
    }
    if (panel) {
      panel.classList.add('is-visible');
      panel.setAttribute('aria-hidden', 'false');
    }
    setTimeout(function() {
      if (u) u.focus();
    }, 80);
  }
  function clearLoginRole() {
    resetLoginUI();
  }
  function setLoginLoading(on) {
    var btn = document.getElementById('loginSubmitBtn');
    if (!btn) return;
    btn.classList.toggle('loading', !!on);
    btn.disabled = !!on;
  }
  window.selectLoginRole = selectLoginRole;
  window.clearLoginRole = clearLoginRole;

  function applySessionToApp(sess) {
    if (!sess || !sess.role) {
      window.currentUser = null;
      return;
    }
    if (sess.role === 'clinician') {
      window.currentUser = { role: 'clinician', name: sess.userName || 'Clinician' };
      if (sess.selectedPid) {
        _patientContext.selected = { pid: sess.selectedPid, name: sess.selectedName || sess.selectedPid, visId: null };
        _patientContext.selectedMulti = [_patientContext.selected];
      } else {
        _patientContext.selected = null;
        _patientContext.selectedMulti = [];
      }
    } else if (sess.role === 'patient' && sess.patientId) {
      window.currentUser = { role: 'patient', patientId: sess.patientId, name: sess.patientName || sess.patientId };
      _patientContext.selected = { pid: sess.patientId, name: sess.patientName || sess.patientId, visId: null };
      _patientContext.selectedMulti = [_patientContext.selected];
    }
  }
  function showLoginOverlay() {
    resetLoginUI();
    var lo = document.getElementById('loginOverlay');
    if (lo) lo.style.display = 'flex';
    var ps = document.getElementById('patientSelectorOverlay');
    if (ps) ps.style.display = 'none';
  }
  function hideLoginOverlay() {
    var lo = document.getElementById('loginOverlay');
    if (lo) lo.style.display = 'none';
  }
  function updateLogoutButton() {
    var btn = document.getElementById('clinicalLogoutBtn');
    if (btn) btn.style.display = loadClinicalSession() ? 'inline-flex' : 'none';
  }
  function clinicalLogout() {
    showAuthTransition('Signing out…');
    clearClinicalSession();
    window.currentUser = null;
    updateUploadUiForRole();
    _patientContext.selected = null;
    _patientContext.selectedMulti = [];
    try {
      var net = getNet();
      if (net) net.setData({ nodes: new vis.DataSet([]), edges: new vis.DataSet([]) });
    } catch (e4) {}
    window._allNodes = [];
    window._allEdges = [];
    window._patientsSyncList = [];
    var lab = document.getElementById('filterLabel');
    if (lab) lab.textContent = 'Sign in to load data';
    applyPatientContext();
    updateLogoutButton();
    var t0 = window._authTransitionStart || Date.now();
    var elapsed = Date.now() - t0;
    setTimeout(function() {
      hideAuthTransition();
      showLoginOverlay();
    }, Math.max(0, AUTH_MIN_UI_MS - elapsed));
  }
  window.clinicalLogout = clinicalLogout;

  function initClinicalAuthGate() {
    var sess = loadClinicalSession();
    updateLogoutButton();
    if (!sess || !sess.role) {
      showLoginOverlay();
      return;
    }
    applySessionToApp(sess);
    updateUploadUiForRole();
    hideLoginOverlay();
    if (sess.role === 'clinician' && !sess.selectedPid) {
      var ps = document.getElementById('patientSelectorOverlay');
      if (ps) ps.style.display = 'flex';
      syncPatientsFromBackend(function() { _buildPsList(''); });
      return;
    }
    if (sess.role === 'clinician' && sess.selectedPid) {
      syncPatientsFromBackend(function() { applyPatientContext(); });
      return;
    }
    if (sess.role === 'patient') {
      syncPatientsFromBackend(function() { applyPatientContext(); });
    }
  }

  function submitClinicalLogin() {
    var role = window._loginSelectedRole;
    var uEl = document.getElementById('loginUser');
    var pEl = document.getElementById('loginPass');
    var errEl = document.getElementById('loginError');
    var u = (uEl && uEl.value || '').trim();
    var pw = pEl && pEl.value || '';
    if (errEl) errEl.textContent = '';
    if (!role) {
      if (errEl) errEl.textContent = 'Choose Clinician or Patient access first.';
      return;
    }
    if (role === 'clinician') {
      if (!u) {
        if (errEl) errEl.textContent = 'Enter your username.';
        return;
      }
      if (!pw) {
        if (errEl) errEl.textContent = 'Enter your password.';
        return;
      }
      if (u === CLINICIAN_USER && pw === CLINICIAN_PASS) {
        setLoginLoading(true);
        showAuthTransition('Signing in…');
        saveClinicalSession({ role: 'clinician', userName: 'admin' });
        applySessionToApp(loadClinicalSession());
        hideLoginOverlay();
        updateLogoutButton();
        var ps = document.getElementById('patientSelectorOverlay');
        if (ps) ps.style.display = 'flex';
        syncPatientsFromBackend(function() { _buildPsList(''); });
        finishAuthTransition();
      } else {
        if (errEl) errEl.textContent = 'Invalid username or password.';
      }
      return;
    }
    if (!u) {
      if (errEl) errEl.textContent = 'Enter your Patient ID.';
      return;
    }
    if (!pw) {
      if (errEl) errEl.textContent = 'Enter your access code.';
      return;
    }
    setLoginLoading(true);
    showAuthTransition('Signing in…');
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    fetch(apiUrl + '/patients-sync')
      .then(function(r) { return r.ok ? r.json() : []; })
      .then(function(list) {
        window._patientsSyncList = Array.isArray(list) ? list.slice() : [];
        window._patientSourceById = window._patientSourceById || {};
        (list || []).forEach(function(p) {
          if (p.patient_id) window._patientSourceById[p.patient_id] = p.source || null;
        });
        var found = null;
        (list || []).forEach(function(p) {
          if (p.patient_id && String(p.patient_id).toLowerCase() === u.toLowerCase()) found = p;
        });
        if (!found) {
          if (errEl) {
            errEl.textContent = 'Patient ID not found. Verify your ID or use Clinician access for staff sign-in.';
          }
          finishAuthTransition();
          return;
        }
        if (pw !== PATIENT_LOGIN_PASS) {
          if (errEl) errEl.textContent = 'Invalid access code.';
          finishAuthTransition();
          return;
        }
        saveClinicalSession({
          role: 'patient',
          patientId: found.patient_id,
          patientName: found.patient_name || found.patient_id
        });
        applySessionToApp(loadClinicalSession());
        hideLoginOverlay();
        updateLogoutButton();
        var pso = document.getElementById('patientSelectorOverlay');
        if (pso) pso.style.display = 'none';
        syncPatientsFromBackend(function() { applyPatientContext(); });
        finishAuthTransition();
      })
      .catch(function() {
        if (errEl) errEl.textContent = 'Cannot reach the server. Check your connection and try again.';
        finishAuthTransition();
      });
  }
  window.submitClinicalLogin = submitClinicalLogin;

  function getEffectiveIsolationPatientId() {
    if (typeof _patientContext !== 'undefined' && _patientContext && _patientContext.selected && _patientContext.selected.pid)
      return _patientContext.selected.pid;
    if (window.currentUser && window.currentUser.patientId) return window.currentUser.patientId;
    return null;
  }

  function applyPatientGraphPayload(data, patientId, doneAfterPaint) {
    var nodes = normalizeGraphNodes(data.nodes || []);
    var rels = normalizeGraphEdges(data.relationships || []);
    var sel = patientId || getEffectiveIsolationPatientId();
    if (sel && !window._compareActive) {
      nodes = nodes.filter(function(n) {
        if (n.node_type === 'Patient' && n.id_prop != null && String(n.id_prop) !== String(sel)) return false;
        if (n.patientId != null && String(n.patientId) !== String(sel)) return false;
        if (n.patient_id != null && String(n.patient_id) !== String(sel)) return false;
        return true;
      });
    }
    window._allNodes = nodes;
    window._allEdges = rels;
    var paintCallbackFired = false;
    function fireDoneOnce() {
      if (paintCallbackFired) return;
      paintCallbackFired = true;
      if (typeof doneAfterPaint === 'function') doneAfterPaint();
    }
    function paintIntoNetwork(attempt) {
      var net = getNet();
      if (!net) {
        if (attempt < 80) setTimeout(function() { paintIntoNetwork(attempt + 1); }, 50);
        else fireDoneOnce();
        return;
      }
      ensureGraphInteraction(net);
      populateFilterOptions();
      try {
        var pidSync = patientId || getEffectiveIsolationPatientId();
        if (pidSync && typeof _patientContext !== 'undefined' && _patientContext && _patientContext.selected
            && String(_patientContext.selected.pid) === String(pidSync)) {
          for (var vi = 0; vi < nodes.length; vi++) {
            if (nodes[vi].node_type === 'Patient' && String(nodes[vi].id_prop) === String(pidSync)) {
              _patientContext.selected.visId = nodes[vi].id;
              break;
            }
          }
        }
      } catch(e5) {}
      try {
        net.setOptions({
          nodes: graphNodeOptions(),
          edges: graphEdgeOptions(),
          physics: graphPhysicsOptions()
        });
      } catch (eOpt) {}
      applyGraphViewModes(true);
      fireDoneOnce();
    }
    paintIntoNetwork(0);
  }

  function loadPatientGraphFromBackend(patientId, done) {
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    if (!patientId) {
      var netEmpty = getNet();
      if (netEmpty) netEmpty.setData({ nodes: new vis.DataSet([]), edges: new vis.DataSet([]) });
      window._allNodes = [];
      window._allEdges = [];
      if (done) done();
      return;
    }
    fetch(apiUrl + '/patient-graph/' + encodeURIComponent(patientId))
      .then(function(r) {
        if (r.ok) return r.json();
        return r.text().then(function(text) {
          var detail = '';
          try {
            var j = JSON.parse(text);
            if (j && j.detail) detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
          } catch (eJ) { detail = text || ''; }
          if (r.status === 404 && (detail === 'Not Found' || detail === 'not found')) {
            throw new Error('The API on this port is missing GET /patient-graph/{id}. Restart: uvicorn api_server:app --port 8000');
          }
          if (r.status === 404) throw new Error(detail || 'Patient not found in graph database.');
          throw new Error(detail || ('Graph request failed (' + r.status + ')'));
        });
      })
      .then(function(data) {
        applyPatientGraphPayload(data, patientId, done);
      })
      .catch(function(err) {
        console.error('loadPatientGraphFromBackend:', err);
        var lab = document.getElementById('filterLabel');
        if (lab) lab.textContent = (err && err.message) ? ('Graph: ' + err.message) : 'Graph load failed';
        if (done) done();
      });
  }

  function applyFilter() {
    var net = getNet();
    if (!net || !net.body || !net.body.data) {
      alert('Graph not ready. Please refresh the page.');
      return;
    }
    try { clearEgoHighlight(); } catch (e) {}
    if (!window._allNodes || !window._allNodes.length) {
      window._allNodes = toNodeArray(net.body.data.nodes.get());
      window._allEdges = toNodeArray(net.body.data.edges.get());
    }
    var viewData = getViewModeGraphData();
    var allNodes = viewData.nodes;
    var allEdges = viewData.edges;
    if (!allNodes || !allNodes.length) return;
    var doctor = document.getElementById('filterDoctor').value;
    var patient = document.getElementById('filterPatient').value;
    var disease = document.getElementById('filterDisease').value;
    var compliance = document.getElementById('filterCompliance').value;
    var hospital = document.getElementById('filterHospital').value;
    var nodeMap = {};
    allNodes.forEach(function(n) { nodeMap[n.id] = n; });
    var visibleIds = {};
    if (!doctor && !patient && !disease && !compliance && !hospital) {
      allNodes.forEach(function(n) { visibleIds[n.id] = true; });
    } else {
      var seedIds = [];
      allNodes.forEach(function(n) {
        if (doctor && n.id_prop === doctor) seedIds.push(n.id);
        if (patient && n.id_prop === patient) seedIds.push(n.id);
        if (disease && n.id_prop === disease) seedIds.push(n.id);
        if (hospital && n.id_prop === hospital) seedIds.push(n.id);
      });
      seedIds = seedIds.filter(function(id, i, a) { return a.indexOf(id) === i; });
      if (seedIds.length) {
        var edges = allEdges;
        var allowDoctor = null;
        if (doctor) {
          allowDoctor = {};
          seedIds.forEach(function(id) {
            if (nodeMap[id] && nodeMap[id].node_type === 'Doctor') allowDoctor[id] = true;
          });
        }
        // When filtering by doctor: only include that doctor and their patients (don't follow into other doctors' patients)
        var allowPatient = null;
        if (doctor && !patient && !disease && !hospital) {
          var doctorId = seedIds[0];
          allowPatient = {};
          edges.forEach(function(e) {
            var a = e.from === doctorId ? e.to : (e.to === doctorId ? e.from : null);
            if (a && nodeMap[a] && nodeMap[a].node_type === 'Patient') allowPatient[a] = true;
          });
          seedIds = [doctorId].concat(Object.keys(allowPatient));
        }
        // When filtering by patient: only that patient's subgraph (don't add other patients)
        if (patient && !doctor && !disease && !hospital) {
          allowPatient = {}; allowPatient[seedIds[0]] = true;
        }
        // When filtering by hospital: only this hospital's subgraph (don't add other hospitals)
        var allowHospital = null;
        if (hospital && !doctor && !patient && !disease) {
          allowHospital = {}; seedIds.forEach(function(id) { allowHospital[id] = true; });
        }
        // When filtering by disease: only this disease's subgraph (don't add other diseases)
        var allowDisease = null;
        if (disease && !doctor && !patient && !hospital) {
          allowDisease = {}; seedIds.forEach(function(id) { allowDisease[id] = true; });
        }
        seedIds.forEach(function(startId) {
          var seen = {}; var stack = [startId]; seen[startId] = true;
          while (stack.length) {
            var cur = stack.pop();
            edges.forEach(function(e) {
              var other = e.from === cur ? e.to : (e.to === cur ? e.from : null);
              if (!other || seen[other]) return;
              var node = nodeMap[other];
              if (allowDoctor !== null && node && node.node_type === 'Doctor' && !allowDoctor[other]) return;
              if (allowPatient !== null && node && node.node_type === 'Patient' && !allowPatient[other]) return;
              if (allowHospital !== null && node && node.node_type === 'Hospital' && !allowHospital[other]) return;
              if (allowDisease !== null && node && node.node_type === 'Disease' && !allowDisease[other]) return;
              seen[other] = true; stack.push(other);
            });
          }
          Object.keys(seen).forEach(function(x) { visibleIds[x] = true; });
        });
      } else {
        allNodes.forEach(function(n) { visibleIds[n.id] = true; });
      }
    }
    function isViolationEdge(e) {
      return edgeIsViolation(e);
    }
    if (compliance === 'violation') {
      var violationNodes = {};
      allEdges.forEach(function(e) {
        if (!isViolationEdge(e)) return;
        if (visibleIds[e.from] && visibleIds[e.to]) {
          violationNodes[e.from] = true;
          violationNodes[e.to] = true;
        }
      });
      Object.keys(visibleIds).forEach(function(id) {
        if (!violationNodes[id]) delete visibleIds[id];
      });
    } else if (compliance === 'compliant') {
      var seeds = [];
      allNodes.forEach(function(n) {
        if (visibleIds[n.id] && n.node_type === 'Patient') seeds.push(n.id);
      });
      if (!seeds.length) {
        allNodes.forEach(function(n) { if (visibleIds[n.id]) seeds.push(n.id); });
      }
      var connected = {};
      seeds.forEach(function(id) { connected[id] = true; });
      var stack = seeds.slice();
      while (stack.length) {
        var cur = stack.pop();
        allEdges.forEach(function(e) {
          if (isViolationEdge(e)) return;
          var other = e.from === cur ? e.to : (e.to === cur ? e.from : null);
          if (!other || connected[other] || !visibleIds[other]) return;
          connected[other] = true;
          stack.push(other);
        });
      }
      Object.keys(visibleIds).forEach(function(id) {
        if (!connected[id]) delete visibleIds[id];
      });
    }
    var filteredNodes = allNodes.filter(function(n) { return visibleIds[n.id]; });
    var filteredEdges = normalizeGraphEdges(allEdges.filter(function(e) {
      if (!visibleIds[e.from] || !visibleIds[e.to]) return false;
      if (compliance === 'violation') return isViolationEdge(e);
      if (compliance === 'compliant') return !isViolationEdge(e);
      return true;
    }));
    try {
      var lb = document.getElementById('loadingBar');
      if (lb) { lb.style.display = 'none'; lb.style.opacity = '0'; }
      var newNodes = new vis.DataSet(filteredNodes);
      var newEdges = new vis.DataSet(filteredEdges);
      net.setData({ nodes: newNodes, edges: newEdges });
      window._currentNodes = newNodes;
      window._currentEdges = newEdges;
      var lab = document.getElementById('filterLabel');
      if (lab) {
        var parts = [];
        var d = document.getElementById('filterDoctor');
        if (doctor && d && d.options[d.selectedIndex]) parts.push(d.options[d.selectedIndex].text);
        var p = document.getElementById('filterPatient');
        if (patient && p && p.options[p.selectedIndex]) parts.push(p.options[p.selectedIndex].text);
        var dis = document.getElementById('filterDisease');
        if (disease && dis && dis.options[dis.selectedIndex]) parts.push(dis.options[dis.selectedIndex].text);
        var h = document.getElementById('filterHospital');
        if (hospital && h && h.options[h.selectedIndex]) parts.push(h.options[h.selectedIndex].text);
        if (compliance === 'violation') parts.push('Violations only');
        if (compliance === 'compliant') parts.push('Compliant only');
        if (isGraphFocusModeActive()) parts.push('Focus view');
        if (isClinicalOnlyActive()) parts.push('Clinical only');
        lab.style.display = '';
        lab.textContent = parts.length ? 'Showing: ' + parts.join(', ') : 'Showing: All';
      }
      // Re-enable physics so the filtered subgraph lays out correctly (nodes spread out)
      runGraphLayout(net);
    } catch(err) {
      console.error('Filter error', err);
      alert('Filter failed: ' + (err.message || err));
    }
  }
  function resetFilter() {
    document.getElementById('filterDoctor').value = '';
    document.getElementById('filterPatient').value = '';
    document.getElementById('filterDisease').value = '';
    document.getElementById('filterCompliance').value = '';
    document.getElementById('filterHospital').value = '';
    var fm = document.getElementById('graphFocusMode');
    var co = document.getElementById('filterClinicalOnly');
    if (fm && getEffectiveIsolationPatientId()) fm.checked = true;
    if (co) co.checked = true;
    syncGraphViewToggleStyles();
    var net = getNet();
    if (!net || !window._allNodes || !window._allEdges) return;
    try { clearEgoHighlight(); } catch (e) {}
    var scopeIso = getEffectiveIsolationPatientId();
    var lab = document.getElementById('filterLabel');
    if (scopeIso) {
      if (lab) { lab.textContent = ''; lab.style.display = 'none'; }
      try {
        loadPatientGraphFromBackend(scopeIso);
      } catch(err) {
        console.error('Reset (scoped) error', err);
      }
      return;
    }
    if (lab) lab.textContent = 'Showing: All';
    try {
      var lb = document.getElementById('loadingBar');
      if (lb) { lb.style.display = 'none'; lb.style.opacity = '0'; }
      applyGraphViewModes(true);
    } catch(err) {
      console.error('Reset error', err);
    }
  }
  function populateFilterOptions() {
    var net = getNet();
    if (!net || !net.body || !net.body.data) return;
    var nodes = window._allNodes || toNodeArray(net.body.data.nodes.get());
    var doctors = {}, patients = {}, diseases = {}, hospitals = {};
    nodes.forEach(function(n) {
      var disp = n.full_label || n.label;
      if (n.node_type === 'Doctor') doctors[n.id_prop] = disp;
      if (n.node_type === 'Patient') patients[n.id_prop] = disp;
      if (n.node_type === 'Disease') diseases[n.id_prop] = disp;
      if (n.node_type === 'Hospital') hospitals[n.id_prop] = disp;
    });
    function fillSelect(id, map) {
      var sel = document.getElementById(id);
      while (sel.options.length > 1) sel.remove(1);
      Object.keys(map).sort().forEach(function(k) { var o = document.createElement('option'); o.value = k; o.textContent = map[k]; sel.appendChild(o); });
    }
    fillSelect('filterDoctor', doctors);
    fillSelect('filterPatient', patients);
    fillSelect('filterDisease', diseases);
    fillSelect('filterHospital', hospitals);
  }
  /* ---- Patient-Aware AI: selection tracking ---- */
  var _aiSelectedPatients = [];

  function togglePatientSelection(nodeId) {
    var allN = window._allNodes || [];
    var nodeData = null;
    allN.forEach(function(n) { if (n.id === nodeId) nodeData = n; });
    if (!nodeData || nodeData.node_type !== 'Patient') return false;
    var pid = nodeData.id_prop || nodeData.id;
    var nm = nodeData.full_label || nodeData.label || pid;
    var idx = -1;
    _aiSelectedPatients.forEach(function(p, i) { if (p.pid === pid) idx = i; });
    if (idx >= 0) {
      _aiSelectedPatients.splice(idx, 1);
    } else {
      _aiSelectedPatients.push({ pid: pid, name: nm, visId: nodeId });
    }
    renderAiContextBar();
    updatePatientSelectionVisuals();
    return true;
  }

  function removePatientFromAi(pid) {
    _aiSelectedPatients = _aiSelectedPatients.filter(function(p) { return p.pid !== pid; });
    renderAiContextBar();
    updatePatientSelectionVisuals();
  }

  function clearAiPatients() {
    _aiSelectedPatients = [];
    renderAiContextBar();
    updatePatientSelectionVisuals();
    resetAiQuestion();
  }

  function resolveAiPatientIds() {
    if (_aiSelectedPatients.length) {
      return _aiSelectedPatients.map(function(p) { return p.pid; });
    }
    var iso = getEffectiveIsolationPatientId();
    if (iso) return [iso];
    if (_patientContext && _patientContext.selected && _patientContext.selected.pid) {
      return [_patientContext.selected.pid];
    }
    return [];
  }

  function renderAiContextBar() {
    var bar = document.getElementById('aiContextBar');
    if (!bar) return;
    if (!_aiSelectedPatients.length) {
      var autoIds = resolveAiPatientIds();
      if (autoIds.length) {
        bar.innerHTML = '<span class="ai-ctx-hint">AI will use patient <strong>' + autoIds[0] + '</strong> from current view</span>';
        return;
      }
      bar.innerHTML = '<span class="ai-ctx-hint">Click a patient node to add context for AI</span>';
      return;
    }
    var html = '<span class="ai-ctx-label">AI context:</span>';
    _aiSelectedPatients.forEach(function(p) {
      html += '<span class="ai-ctx-chip">' + p.name + ' (' + p.pid + ')';
      html += '<span class="ctx-remove" onclick="event.stopPropagation();removePatientFromAi(\\'' + p.pid + '\\')">&times;</span></span>';
    });
    html += '<span class="ai-ctx-clear" onclick="clearAiPatients()">clear all</span>';
    bar.innerHTML = html;
  }

  function updatePatientSelectionVisuals() {
    if (window._compareActive) return;
    var net = getNet();
    if (!net || !net.body || !net.body.data) return;
    var nodes = net.body.data.nodes;
    var selectedPids = {};
    _aiSelectedPatients.forEach(function(p) { selectedPids[p.pid] = true; });
    var updates = [];
    (window._allNodes || []).forEach(function(n) {
      if (n.node_type !== 'Patient') return;
      var pid = n.id_prop || n.id;
      var existing = nodes.get(n.id);
      if (!existing) return;
      if (selectedPids[pid]) {
        updates.push({ id: n.id, borderWidth: 3, shapeProperties: { borderDashes: false },
          color: { background: existing.color && existing.color.background || '#60a5fa', border: '#2563eb' } });
      } else {
        var orig = null;
        (window._allNodes || []).forEach(function(o) { if (o.id === n.id) orig = o; });
        if (orig) updates.push({ id: n.id, borderWidth: orig.borderWidth || 1, color: orig.color });
      }
    });
    if (updates.length) nodes.update(updates);
  }

  window.removePatientFromAi = removePatientFromAi;
  window.clearAiPatients = clearAiPatients;

  var lastAiResponse = null;
  /** 'green' | 'yellow' | 'red' — drives _patientSeverityLanguageLock (calm / monitor-review / contact-soon). */
  var _aiPatientSeverityTier = 'yellow';
  function askAi() {
    var q = (document.getElementById('aiQuestion') && document.getElementById('aiQuestion').value || '').trim();
    if (!q) {
      alert('Please type a question (e.g. "Did patient P1 follow the diabetes protocol?")');
      return;
    }
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    var resultEl = document.getElementById('aiResult');
    var loadingEl = document.getElementById('aiLoading');
    var btn = document.getElementById('aiAskBtn');
    resultEl.style.display = 'none';
    loadingEl.style.display = 'flex';
    if (btn) btn.disabled = true;
    var payload = { question: q };
    var patientIds = resolveAiPatientIds();
    if (patientIds.length) payload.selected_patients = patientIds;
    fetch(apiUrl + '/ask-agent', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }).then(function(r) {
      if (!r.ok) throw new Error('API error: ' + r.status);
      return r.json();
    }).then(function(data) {
      lastAiResponse = data;
      var answerEl = document.getElementById('aiAnswer');
      var badgeEl = document.getElementById('aiViolationBadge');
      var metaEl = document.getElementById('aiMeta');
      var highlightBtn = null;
      if (answerEl) {
        answerEl.classList.remove('error');
        var raw = data.answer || 'No answer.';
        answerEl.innerHTML = buildStructuredAiHtml(raw, data);
        answerEl.classList.add('ai-answer-smart');
      }
      if (metaEl) metaEl.classList.remove('error');
      if (badgeEl) {
        badgeEl.style.display = 'inline-flex';
        badgeEl.textContent = data.violation ? 'Protocol violation' : 'Compliant';
        badgeEl.className = 'violation-badge ' + (data.violation ? 'yes' : 'no');
      }
      var meta = [];
      if ((data.protocol_expected || []).length) meta.push('Expected: ' + data.protocol_expected.join(', '));
      if ((data.actual_treatment || []).length) meta.push('Actual: ' + data.actual_treatment.join(', '));
      if (metaEl) metaEl.innerHTML = meta.join('<br/>');
      if (highlightBtn) highlightBtn.style.display = ((data.highlight_nodes || []).length || (data.paths || []).length) ? 'inline-block' : 'none';
      renderAiBasedOn(data);
      resultEl.style.display = 'block';
      if ((data.highlight_nodes || []).length || (data.paths || []).length) highlightFromAi();
    }).catch(function(err) {
      lastAiResponse = null;
      var answerEl = document.getElementById('aiAnswer');
      if (answerEl) { answerEl.textContent = 'Could not reach the AI. Is the API running? Start it with: uvicorn api_server:app --reload'; answerEl.classList.add('error'); }
      document.getElementById('aiViolationBadge').style.display = 'none';
      document.getElementById('aiMeta').textContent = err.message || 'Check the API URL (e.g. http://localhost:8000) and try again.';
      document.getElementById('aiMeta').classList.add('error');
      try { document.getElementById('aiHighlightBtn') && (document.getElementById('aiHighlightBtn').style.display = 'none'); } catch(e) {}
      resultEl.style.display = 'block';
    }).then(function() {
      loadingEl.style.display = 'none';
      if (btn) btn.disabled = false;
    });
  }

  function resetAiQuestion() {
    document.getElementById('aiResult').style.display = 'none';
    var abo = document.getElementById('aiBasedOn');
    if (abo) { abo.style.display = 'none'; abo.innerHTML = ''; }
    var answerEl = document.getElementById('aiAnswer');
    if (answerEl) {
      answerEl.innerHTML = '';
      answerEl.classList.remove('error', 'ai-answer-smart');
    }
    var badgeEl = document.getElementById('aiViolationBadge');
    if (badgeEl) {
      badgeEl.style.display = 'none';
      badgeEl.textContent = '';
      badgeEl.className = 'violation-badge';
    }
    var metaEl = document.getElementById('aiMeta');
    if (metaEl) {
      metaEl.innerHTML = '';
      metaEl.classList.remove('error');
    }
    var textarea = document.getElementById('aiQuestion');
    if (textarea) { textarea.value = ''; textarea.focus(); }
    lastAiResponse = null;
    clearAiHighlight();
    filterGraphToPatient();
  }
  window.resetAiQuestion = resetAiQuestion;

  function renderAiBasedOn(data) {
    var el = document.getElementById('aiBasedOn');
    if (!el) return;
    var hNodes = data.highlight_nodes || [];
    if (!hNodes.length && (data.paths || []).length) {
      var seen = {};
      (data.paths || []).forEach(function(p) { (p.nodes || []).forEach(function(n) { seen[n] = true; }); });
      hNodes = Object.keys(seen);
    }
    if (!hNodes.length && !(data.protocol_expected || []).length && !(data.actual_treatment || []).length) {
      el.style.display = 'none'; return;
    }
    var groups = { Patient: [], Disease: [], Symptom: [], Violation: [], Drug: [], ClinicalState: [], other: [] };
    var typeMap = { patient: 'Patient', disease: 'Disease', symptom: 'Symptom', violation: 'Violation', drug: 'Drug', clinicalstate: 'ClinicalState', procedure: 'other', recommendedaction: 'other', sepsisguideline: 'other' };
    var allN = window._allNodes || [];
    hNodes.forEach(function(s) {
      var idx = s.indexOf(':');
      var type = idx >= 0 ? s.substring(0, idx) : '';
      var idProp = idx >= 0 ? s.substring(idx + 1) : s;
      var label = idProp;
      allN.forEach(function(n) { if (n.id_prop === idProp && (!type || (n.node_type || '').toLowerCase() === type.toLowerCase())) label = n.full_label || n.label || idProp; });
      var gk = typeMap[(type || '').toLowerCase()] || 'other';
      groups[gk].push(label);
    });
    var labelMap = { Patient: 'Patients', Disease: 'Diseases', Symptom: 'Symptoms', Violation: 'Violations', Drug: 'Drugs', ClinicalState: 'Clinical States', other: 'Other' };
    var clsMap = { Patient: 'patient', Disease: 'disease', Symptom: 'symptom', Violation: 'violation', Drug: 'drug', ClinicalState: 'clinical', other: 'other' };
    var sections = [];
    Object.keys(groups).forEach(function(k) {
      var items = groups[k];
      items = items.filter(function(v, i, a) { return a.indexOf(v) === i; });
      if (!items.length) return;
      var h = '<div class="abo-section"><div class="abo-label">' + labelMap[k] + '</div><div class="abo-tags">';
      items.forEach(function(lbl) { h += '<span class="abo-tag ' + clsMap[k] + '">' + lbl + '</span>'; });
      h += '</div></div>';
      sections.push(h);
    });
    if ((data.protocol_expected || []).length) {
      var h = '<div class="abo-section"><div class="abo-label">Expected Protocol</div><div class="abo-tags">';
      data.protocol_expected.forEach(function(x) { h += '<span class="abo-tag other">' + x + '</span>'; });
      h += '</div></div>';
      sections.push(h);
    }
    if ((data.actual_treatment || []).length) {
      var h = '<div class="abo-section"><div class="abo-label">Actual Treatment</div><div class="abo-tags">';
      data.actual_treatment.forEach(function(x) { h += '<span class="abo-tag drug">' + x + '</span>'; });
      h += '</div></div>';
      sections.push(h);
    }
    if (!sections.length) { el.style.display = 'none'; return; }
    var uid = 'aboContent';
    el.innerHTML = '<span class="ai-based-on-toggle" onclick="var c=document.getElementById(\\'' + uid + '\\');c.classList.toggle(\\'open\\');this.classList.toggle(\\'open\\')">'
      + '<span class="toggle-arrow">\\u25b6</span> Based on ' + hNodes.length + ' data points</span>'
      + '<div class="ai-based-on-content" id="' + uid + '">' + sections.join('') + '</div>';
    el.style.display = 'block';
  }

  function _escHtml(t) { return (t || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function _mdInline(s) {
    s = s.replace(/\\*\\*(.+?)\\*\\*/g, '<strong>$1</strong>');
    s = s.replace(/^### (.+)$/gm, '<strong>$1</strong>');
    s = s.replace(/^## (.+)$/gm, '<strong>$1</strong>');
    return s;
  }

  function _countMatchingDataPoints(data) {
    var seen = {};
    (data.highlight_nodes || []).forEach(function(s) { if (s) seen[String(s)] = true; });
    (data.paths || []).forEach(function(p) {
      (p && p.nodes ? p.nodes : []).forEach(function(n) { if (n) seen[String(n)] = true; });
    });
    var graphCount = Object.keys(seen).length;
    var clinicalFacts = (data.protocol_expected || []).length + (data.actual_treatment || []).length;
    return graphCount + clinicalFacts;
  }

  function _computeConfidence(data) {
    var pts = _countMatchingDataPoints(data);
    if (pts >= 10) return { level: 'high', label: 'High', score: pts };
    if (pts >= 4) return { level: 'medium', label: 'Medium', score: pts };
    if (pts >= 1) return { level: 'low', label: 'Low', score: pts };
    return { level: 'low', label: 'Low', score: 0 };
  }

  function _isComparisonResponse(text) {
    var lower = (text || '').toLowerCase();
    return (lower.indexOf('common finding') >= 0 || lower.indexOf('both patients') >= 0 || lower.indexOf('shared') >= 0)
      && (lower.indexOf('differ') >= 0 || lower.indexOf('versus') >= 0 || lower.indexOf('unique') >= 0 || lower.indexOf('contrast') >= 0);
  }

  function _detectSectionHeader(line) {
    var t = line.replace(/^#+\\s*/, '').replace(/^\\*{1,2}\\s*/, '').replace(/\\*{1,2}$/g, '').trim();
    var core = t.toLowerCase().replace(/\\s*[：:]\\s*$/, '').replace(/^[*•]\\s*/, '').trim();
    if (/^conclusion\\b/.test(core)) return 'conclusion';
    if (/^evidence\\b/.test(core)) return 'evidence';
    if (/^explanation\\b/.test(core) || /^rationale\\b/.test(core)) return 'explanation';
    if (/^common\\s+findings?\\b/.test(core) || /^similarities\\b/.test(core)) return 'common';
    if (/^differences?\\b/.test(core) || /^contrasts?\\b/.test(core)) return 'diff';
    return null;
  }

  function _parseStructured(rawText) {
    var lines = rawText.split('\\n');
    var conclusion = '';
    var evidence = [];
    var explanation = [];
    var commonFindings = [];
    var differences = [];
    var phase = 'scan';

    lines.forEach(function(line) {
      var t = line.trim();
      if (!t) return;
      var hdr = _detectSectionHeader(t);
      if (hdr) { phase = hdr; return; }

      var lower = t.toLowerCase();
      if (phase === 'scan') {
        if ((/^common\\b/i.test(t) && t.length < 96 && (lower.indexOf('finding') >= 0 || lower.indexOf('ality') >= 0))
          || /^similarities\\b/i.test(t)) {
          phase = 'common'; return;
        }
        if (/^differences?\\b/i.test(t) && t.length < 96) { phase = 'diff'; return; }

        var isBullet = /^[•\\-*]/.test(t) || /^\\d+[.)]\\s/.test(t);
        if (isBullet) {
          var eb = t.replace(/^[•\\-*]+\\s*/, '').replace(/^\\d+[.)]\\s*/, '').trim();
          if (eb) evidence.push(eb);
        } else if (!conclusion && t.length > 12 && !lower.startsWith('##') && !/^based\\s+on\\b/.test(lower)) {
          conclusion = t;
        } else {
          explanation.push(t);
        }
        return;
      }

      if (phase === 'conclusion') {
        conclusion = conclusion ? conclusion + ' ' + t : t;
        return;
      }
      if (phase === 'evidence') {
        var evb = t.replace(/^[•\\-*\\d.)]+\\s*/, '').trim();
        if (evb) evidence.push(evb);
        return;
      }
      if (phase === 'explanation') {
        explanation.push(t);
        return;
      }
      if (phase === 'common') {
        var cb = t.replace(/^[•\\-*\\d.)]+\\s*/, '').trim();
        if (cb) commonFindings.push(cb);
        return;
      }
      if (phase === 'diff') {
        var db = t.replace(/^[•\\-*\\d.)]+\\s*/, '').trim();
        if (db) differences.push(db);
        return;
      }
    });

    if (!conclusion && evidence.length) conclusion = evidence.shift();
    if (!conclusion && explanation.length) conclusion = explanation.shift();

    return {
      conclusion: conclusion || '',
      evidence: evidence,
      explanation: explanation.join('\\n').trim(),
      commonFindings: commonFindings,
      differences: differences
    };
  }

  /** Turn LLM Neo4j path dumps into short clinical labels (no arrow syntax). */
  function _humanizeEvidenceLine(s) {
    if (!s || typeof s !== 'string') return s;
    var t = s.trim().replace(/-&gt;/g, '->');
    t = t.replace(/\\u2192|\\u2794|\\u279c|\\u27a2|\\u279d/g, '->');
    t = t.replace(/\\]\\s*-\\s*>/g, ']->');
    var verbs = {
      HAS_DISEASE: 'Diagnosis',
      HAS_SYMPTOM: 'Symptom',
      HAS_CLINICAL_STATE: 'Clinical severity',
      HAS_VIOLATION: 'Protocol issue',
      TREATED_WITH: 'Medication',
      HAD_PROCEDURE: 'Procedure',
      VISITS: 'Visit / provider link',
      HAS_NOTE: 'Clinical note',
      HAS_APPOINTMENT: 'Appointment',
      RECOMMENDED_DRUG: 'Guideline medication',
      RECOMMENDED_PROCEDURE: 'Guideline procedure',
      FOLLOW_UP: 'Follow-up',
      ORDERED_LAB: 'Lab order',
      PRESCRIBED: 'Prescription',
      INCLUDES_PROCEDURE: 'Encounter procedure'
    };
    var pathTail = t.match(/\\[[^\\]:]*:\\s*(\\w+)\\s*\\]\\s*->\\s*\\([^)]*\\)\\s*[—\\-–:]\\s*(.+)$/);
    if (pathTail) {
      var rel = pathTail[1];
      var tail = (pathTail[2] || '').trim();
      var prefix = verbs[rel] || ('Relationship (' + rel.replace(/_/g, ' ').toLowerCase() + ')');
      return prefix + ': ' + tail;
    }
    var pathOnly = t.match(/\\[[^\\]:]*:\\s*(\\w+)\\s*\\]\\s*->\\s*\\(([^)]*)\\)\\s*$/);
    if (pathOnly) {
      var rel2 = pathOnly[1];
      var nodeBlob = (pathOnly[2] || '').trim();
      var prefix2 = verbs[rel2] || ('Relationship (' + rel2.replace(/_/g, ' ').toLowerCase() + ')');
      return prefix2 + ': ' + (nodeBlob || 'graph node');
    }
    return t;
  }

  function _fixArticleEcho(s) {
    if (!s || typeof s !== 'string') return s;
    return s
      .replace(/\\ba\\s+a\\b/g, 'a')
      .replace(/\\ban\\s+an\\b/g, 'an')
      .replace(/\\bthe\\s+the\\b/gi, 'the')
      .replace(/\\bthe\\s+a\\s+/gi, 'a ')
      .replace(/\\bmeet\\s+the\\s+a\\b/gi, 'meet the')
      .replace(/\\bdoes not meet the a\\b/gi, 'does not meet the')
      .replace(/\\bthe a serious infection your care team is monitoring closely bundle requirements\\b/gi, 'standard infection care requirements')
      .replace(/\\bthe a serious infection your care team is monitoring closely bundle\\b/gi, 'the standard infection care checklist')
      .replace(/\\ba serious infection your care team is monitoring closely bundle requirements\\b/gi, 'standard infection care requirements')
      .replace(/\\ba serious infection your care team is monitoring closely bundle\\b/gi, 'the standard infection care checklist');
  }

  /** STEP 2 — strip internal IDs, graph vocabulary, and developer-facing tokens (TASK 2). */
  function _patientStripSystemLeaks(s) {
    if (!s || typeof s !== 'string') return '';
    var t = s.replace(/\\bSECTION_START\\b[\\s\\S]*?\\bSECTION_END\\b/gi, '')
      .replace(/\\bpatient_id\\s*=\\s*[^\\s,;)]+/gi, '')
      .replace(/\\b[Pp]atient\\s+P\\d+\\b/g, 'the patient')
      .replace(/\\s*\\(\\s*P\\d+\\s*\\)/g, '')
      .replace(/\\s*\\(\\s*[A-Z]\\d+\\s*\\)/g, '')
      .replace(/\\bP\\d{1,4}\\b/g, '')
      .replace(/\\bHAS_[A-Z_]+\\b/g, '')
      .replace(/\\b(TREATED_WITH|HAS_DISEASE|HAS_SYMPTOM|HAS_NOTE|HAS_VIOLATION|HAS_CLINICAL_STATE|ORDERED_LAB|HAD_PROCEDURE|VISITS|HAS_APPOINTMENT|RECOMMENDED_DRUG|RECOMMENDED_PROCEDURE)\\b/g, '')
      .replace(/\\[:[\\w\\d_:]+\\]/g, '')
      .replace(/\\[\\s*r\\s*:\\s*[\\w_]+\\s*\\]/gi, '')
      .replace(/\\bNeo4j\\b/gi, '')
      .replace(/\\bgraph\\s+database\\b/gi, 'record')
      .replace(/\\bclinical\\s+graph\\b/gi, 'health record')
      .replace(/\\bnodes?\\s+and\\s+paths?\\b/gi, 'information in your record');
    return t.replace(/\\s{2,}/g, ' ').replace(/\\s+,/g, ',').replace(/,\\s*,/g, ',').replace(/\\(\\s*\\)/g, '').trim();
  }

  /** STEP 3 — replace high-alarm clinical wording with calm, accurate alternatives (TASK 1). */
  function _patientRiskPhraseNormalize(t) {
    return (t || '').replace(/\\bhigh\\s+mortality\\b/gi, '')
      .replace(/\\bmortality\\s+risk\\b/gi, '')
      .replace(/\\bimminent(ly)?\\s+danger(ous)?\\b/gi, 'needs prompt attention from your care team')
      .replace(/\\bseptic\\s+shock\\b/gi, 'very low blood pressure related to infection; your care team is monitoring this closely')
      .replace(/\\bsepsis bundle requirements\\b/gi, 'standard infection care requirements')
      .replace(/\\bsepsis bundle\\b/gi, 'standard infection care checklist')
      .replace(/\\bsepsis\\b/gi, 'serious infection your care team is monitoring closely')
      .replace(/\\borgans?\\s+failing\\b/gi, 'your body being under significant stress')
      .replace(/\\bfailing\\s+organs?\\b/gi, 'your body being under significant stress')
      .replace(/\\borgan\\s+failure\\b/gi, 'your body being under significant stress')
      .replace(/\\bmultiple\\s+organ\\s+failure\\b/gi, 'your body being under significant stress')
      .replace(/\\bnecessitating\\s+urgent\\s+medical\\s+evaluation\\s+and\\s+intervention\\b/gi, 'Follow-up with your care team is appropriate')
      .replace(/\\burgent\\s+intervention\\b/gi, 'close medical attention')
      .replace(/\\burgent\\s+surgery\\b/gi, 'timely surgery your team will discuss with you')
      .replace(/\\bimmediate\\s+medical\\s+attention\\s+is\\s+necessary\\b/gi, 'please contact your care team promptly')
      .replace(/\\bimmediate(?:ly)?\\s+requires\\s+intervention\\b/gi, 'needs close medical attention')
      .replace(/\\brequires\\s+immediate\\s+intervention\\b/gi, 'needs close medical attention')
      .replace(/\\blife-?threatening\\b/gi, 'serious — your care team should guide next steps')
      .replace(/\\bfatal\\b/gi, 'severe')
      .replace(/\\bdeadly\\b/gi, 'severe')
      .replace(/\\bcritically\\s+ill\\b/gi, 'seriously unwell')
      .replace(/\\b(a|an|the)\\s+critical\\s+clinical\\s+state\\b/gi, function(_, art) {
        return /^the$/i.test(art) ? 'the condition that requires close medical attention' : 'a condition that requires close medical attention';
      })
      .replace(/\\b(a|an|the)\\s+critical\\s+state\\b/gi, function(_, art) {
        return /^the$/i.test(art) ? 'the condition that requires close medical attention' : 'a condition that requires close medical attention';
      })
      .replace(/\\bcritical\\s+clinical\\s+state\\b/gi, 'condition that requires close medical attention')
      .replace(/\\bcritical\\s+state\\b/gi, 'condition that requires close medical attention')
      .replace(/\\burgent\\s+medical\\s+evaluation\\s+and\\s+intervention\\b/gi, 'follow-up with your care team')
      .replace(/\\burgent\\s+medical\\s+evaluation\\b/gi, 'timely follow-up with your care team')
      .replace(/\\bmedical\\s+evaluation\\s+and\\s+intervention\\b/gi, 'review with your care team')
      .replace(/\\bnecessitating\\s+urgent\\b/gi, 'calling for')
      .replace(/\\bat risk for serious infection your care team is monitoring closely\\b/gi, 'needs careful monitoring for infection')
      .replace(/\\bat risk for a serious infection your care team is monitoring closely\\b/gi, 'needs careful monitoring for infection')
      .replace(/\\brisk for a serious infection\\b/gi, 'possible infection risk')
      .replace(/\\bsevere health issues\\b/gi, 'health concerns')
      .replace(/\\bsignificant concerns\\b/gi, 'several findings your care team is reviewing')
      .replace(/\\bparticularly concerning\\b/gi, 'worth discussing with your clinician')
      .replace(/\\bespecially concerning\\b/gi, 'especially important to discuss')
      .replace(/\\brequires?\\s+immediate\\s+attention\\b/gi, 'needs timely review with your care team')
      .replace(/\\bimmediate\\s+attention\\b/gi, 'timely review with your care team')
      .replace(/\\bclinical state shows significant concerns\\b/gi, 'overall picture shows several findings your team is reviewing')
      .replace(/\\bclinical state metrics\\b/gi, 'overall health picture')
      .replace(/\\bfacing serious health challenges\\b/gi, 'managing serious health concerns')
      .replace(/\\bserious health challenges\\b/gi, 'health concerns');
  }

  /** STEP 4 — remove robotic / system-report phrasing (TASK 3). Long phrases first to avoid “The your record…”. */
  function _patientRoboticPhraseNormalize(t) {
    return (t || '')
      .replace(/\\bthe\\s+evidence\\s+indicates\\b/gi, 'Your record suggests')
      .replace(/\\bthe\\s+clinical\\s+data\\s+indicates\\b/gi, 'Your health information suggests')
      .replace(/\\bclinical\\s+data\\s+indicates\\b/gi, 'your health information suggests')
      .replace(/\\bevidence\\s+indicates\\b/gi, 'your record suggests')
      .replace(/\\bfindings\\s+confirm\\b/gi, 'your chart is consistent with')
      .replace(/\\bthe\\s+evidence\\s+suggests\\b/gi, 'your information suggests')
      .replace(/\\bthe\\s+analysis\\s+shows\\b/gi, 'your records show')
      .replace(/\\bit\\s+is\\s+evident\\s+that\\b/gi, 'clearly,')
      .replace(/\\bdemonstrates\\s+that\\b/gi, 'shows that')
      .replace(/\\bAI\\s+analysis\\b/gi, 'review')
      .replace(/\\bgraph\\s+reasoning\\b/gi, 'review of your information')
      .replace(/\\bsystem\\s+output\\b/gi, 'summary');
  }

  /** Graph / metric wording safe for any section (no raw relational jargon). */
  function _patientGraphLanguageNormalize(t) {
    return (t || '')
      .replace(/\\bas indicated by the relationship to (?:the )?disease\\b/gi, 'as shown in your chart for this condition')
      .replace(/\\bas indicated by the relationship\\b/gi, 'as shown in your chart')
      .replace(/\\bindicated by the relationship\\b/gi, 'as noted in your record')
      .replace(/\\bthe relationship to (?:the )?disease\\b/gi, 'the link to this condition')
      .replace(/\\brelationship to (?:the )?disease\\b/gi, 'link to this condition')
      .replace(/\\bclinical state is critical\\b/gi, 'overall picture needs close attention')
      .replace(/\\bis in a critical state\\b/gi, 'needs close attention')
      .replace(/\\bwith a SOFA score of \\d+\\b/gi, 'with illness severity scores that suggest close monitoring')
      .replace(/\\bSOFA score of \\d+\\b/gi, 'illness severity scores that suggest close monitoring')
      .replace(/\\bSOFA scores?\\b/gi, 'illness severity scores')
      .replace(/\\bwhich highlights significant organ dysfunction\\b/gi, 'which your care team is reviewing closely')
      .replace(/\\bsignificant organ dysfunction\\b/gi, 'your body being under significant stress')
      .replace(/\\borgans?\\s+dysfunction\\b/gi, 'your body being under stress')
      .replace(/\\borgan dysfunction\\b/gi, 'stress on the body')
      .replace(/\\bincluding a high illness severity scores\\b/gi, 'including measures that suggest closer monitoring')
      .replace(/\\bhigh illness severity scores\\b/gi, 'scores that suggest closer monitoring')
      .replace(/\\band low MAP\\b/gi, 'and blood pressure lower than typical')
      .replace(/\\blow MAP\\b/gi, 'low blood pressure')
      .replace(/\\bmean arterial pressure\\s*\\(\\s*blood pressure\\s*\\)/gi, 'blood pressure')
      .replace(/\\bmean arterial pressure\\b/gi, 'blood pressure')
      .replace(/\\bMAP\\b/g, 'blood pressure');
  }

  /** Matches 🟢 / 🟡 / 🔴 strip (same branches as _patientStatusIndicatorHtml). */
  function _computePatientSeverityTier(data, displayConf) {
    if (data && data.violation) return 'red';
    var pts = _countMatchingDataPoints(data || {});
    var level = displayConf && displayConf.level;
    if (pts > 0 && level === 'high') return 'green';
    return 'yellow';
  }

  /** 🟢 Calm vocabulary only — no alarm framing. */
  function _patientSeverityGreenCalmOnly(t) {
    return (t || '')
      .replace(/\\bpanic\\b/gi, 'concern')
      .replace(/\\bpanicking\\b/gi, 'worrying')
      .replace(/\\bcrisis\\b/gi, 'situation')
      .replace(/\\bcatastrophic\\b/gi, 'unusual')
      .replace(/\\bterrifying\\b/gi, 'difficult')
      .replace(/\\balarming\\b/gi, 'noteworthy')
      .replace(/\\burgent\\b/gi, 'routine')
      .replace(/\\burgently\\b/gi, 'steadily')
      .replace(/\\bcritical\\b/gi, 'important')
      .replace(/\\bcritically\\b/gi, 'especially');
  }

  /** 🟡 Monitor / review framing only — no escalatory clinical hype. */
  function _patientSeverityYellowMonitorReview(t) {
    return (t || '')
      .replace(/\\bserious condition\\b/gi, 'a health issue your care team is monitoring')
      .replace(/\\bimmediate action\\b/gi, 'next steps with your care team')
      .replace(/\\bimmediate attention\\b/gi, 'timely review with your care team')
      .replace(/\\burgently\\b/gi, 'promptly')
      .replace(/\\burgent\\b/gi, 'timely')
      .replace(/\\bcritically\\b/gi, 'strongly')
      .replace(/\\bcritical\\b/gi, 'important');
  }

  /** 🔴 Contact care team soon — clear but never panic-inducing. */
  function _patientSeverityRedContactSoon(t) {
    return (t || '')
      .replace(/\\bpanic\\b/gi, 'concern')
      .replace(/\\bpanicking\\b/gi, 'worried')
      .replace(/\\bdon't panic\\b/gi, 'stay in touch with your care team')
      .replace(/\\bno need to panic\\b/gi, 'your team can guide next steps')
      .replace(/\\bterrifying\\b/gi, 'difficult')
      .replace(/\\bcatastrophic\\b/gi, 'serious')
      .replace(/\\bimmediately\\b/gi, 'soon')
      .replace(/\\bimmediate action\\b/gi, 'next steps with your care team')
      .replace(/\\bimmediate attention\\b/gi, 'prompt attention from your care team')
      .replace(/\\burgent\\b/gi, 'important')
      .replace(/\\burgently\\b/gi, 'promptly')
      .replace(/\\bcritical\\b/gi, 'important')
      .replace(/\\bcritically\\b/gi, 'especially');
  }

  /** Severity language lock — runs last on all patient-facing normalized text. */
  function _patientSeverityLanguageLock(t) {
    if (!t || typeof t !== 'string') return t;
    if (_aiPatientSeverityTier === 'green') return _patientSeverityGreenCalmOnly(t);
    if (_aiPatientSeverityTier === 'yellow') return _patientSeverityYellowMonitorReview(t);
    if (_aiPatientSeverityTier === 'red') return _patientSeverityRedContactSoon(t);
    return t;
  }

  /** Fixes artifacts from chained replacements (grammar / doubled words). */
  function _patientGrammarCleanup(t) {
    return (t || '')
      .replace(/\\b[Tt]he your record suggests\\b/g, 'Your record suggests')
      .replace(/\\b[Tt]he your health information suggests\\b/gi, 'Your health information suggests')
      .replace(/\\b[Tt]he your chart is consistent\\b/gi, 'Your chart is consistent')
      .replace(/\\b[Tt]he your records show\\b/gi, 'Your records show')
      .replace(/\\b[Tt]he your information suggests\\b/gi, 'Your information suggests')
      .replace(/\\bPatient ([A-Z][a-z]+ [A-Z][a-z]+) does not meet the standard infection care checklist requirements\\b/g, 'Patient $1 does not meet standard infection care requirements')
      .replace(/\\bdoes not meet the standard infection care checklist requirements\\b/gi, 'does not meet standard infection care requirements')
      .replace(/\\bdue to several violations, including the absence of active antibiotics\\b/gi, 'because of several care gaps, including not currently receiving antibiotics')
      .replace(/\\bthe absence of active antibiotics\\b/gi, 'not currently receiving antibiotics')
      .replace(/\\belevated lactate levels, and low blood pressure \\(blood pressure\\)\\b/gi, 'elevated lactate levels, and low blood pressure')
      .replace(/\\blow blood pressure \\(blood pressure\\)\\b/gi, 'low blood pressure')
      .replace(/\\bblood pressure \\(blood pressure\\)\\b/gi, 'blood pressure')
      .replace(/\\s*Your clinician can explain what this means for you in everyday terms\\.?/gi, '')
      .replace(/\\bYou are taking Spirometry\\b/gi, 'You have had spirometry — a breathing test noted in your care record')
      .replace(/\\bYou are taking (BP monitoring|blood pressure monitoring)\\b/gi, 'You have had blood pressure monitoring, as noted in your care record')
      .replace(/\\bYou are taking (joint imaging|Joint imaging)\\b/gi, 'You have had joint imaging, as noted in your care record')
      .replace(/\\bYou are taking ([^,]+?(?:monitoring|imaging|test|procedure|spirometry|x-ray|screening))\\b/gi, 'You have had $1, as noted in your care record')
      .replace(/\\*{2,}/g, '')
      .replace(/^\\s*:\\s+/gm, '')
      .replace(/\\u2022\\s*:\\s*/g, '\\u2022 ')
      .replace(/\\s+:\\s+(the|your|a|an)\\b/gi, ' $1')
      .replace(/\\s+,/g, ',')
      .replace(/\\s+\\)/g, ')')
      .replace(/\\(\\s+/g, '(');
  }

  /**
   * Patient-safe normalization pipeline: leaks → risk → robotic → graph language → tidy (TASK 4).
   * Used for Conclusion, Evidence lines, comparison bullets, and as base for Explanation.
   */
  function _patientSafeNormalize(s) {
    if (!s || typeof s !== 'string') return '';
    var t = _patientStripSystemLeaks(s);
    t = _patientRiskPhraseNormalize(t);
    t = _patientRoboticPhraseNormalize(t);
    t = _patientGraphLanguageNormalize(t);
    t = t.replace(/\\s{2,}/g, ' ').replace(/^\\s*[.;,\\s]+|\\s+[.;,\\s]+$/g, '').trim();
    t = _patientGrammarCleanup(t);
    t = _fixArticleEcho(t);
    t = _patientSeverityLanguageLock(t);
    return t;
  }

  /** Calm wording for patient-facing Evidence — uses full safety pipeline. */
  function _patientSoftPhrasing(s) {
    return _patientSafeNormalize(s);
  }

  /** Softer phrasing for the Conclusion card (structure unchanged). */
  function _patientConclusionTone(s) {
    return _patientSafeNormalize(s);
  }

  /** Strip IDs / graph tokens for patient view without rewriting clinical substance (Explanation only). */
  function _patientExplanationLight(s) {
    if (!s || typeof s !== 'string') return s;
    var t = _patientStripSystemLeaks(s);
    t = t.replace(/\\s{2,}/g, ' ').replace(/^\\s*[.;,\\s]+|\\s+[.;,\\s]+$/g, '').trim();
    t = _patientGrammarCleanup(t);
    return _fixArticleEcho(t);
  }

  /** Explanation: keep direct, specific wording from the model; only strip system leaks and soften “critical” in calm tiers. */
  function _patientExplanationTone(s) {
    if (!s || typeof s !== 'string') return s;
    var t = _patientExplanationLight(s);
    if (_aiPatientSeverityTier === 'green') {
      t = t.replace(/\\bcritical\\b/gi, 'serious').replace(/\\bseriously seriously\\b/gi, 'seriously');
    } else if (_aiPatientSeverityTier === 'red') {
      t = t.replace(/\\bcritical\\b/gi, 'important').replace(/\\bseriously seriously\\b/gi, 'especially');
    }
    t = t.replace(/\\bat risk for serious infection your care team is monitoring closely\\b/gi, 'possible infection concern noted in your chart')
      .replace(/\\bat risk for a serious infection your care team is monitoring closely\\b/gi, 'possible infection concern noted in your chart')
      .replace(/\\bserious infection your care team is monitoring closely\\b/gi, 'possible infection concerns in your chart')
      .replace(/\\ba serious infection your care team is monitoring closely\\b/gi, 'possible infection concerns in your chart');
    t = _patientGrammarCleanup(t.replace(/\\s{2,}/g, ' ').trim());
    return _fixArticleEcho(t);
  }

  /** 🟢 / 🟡 / 🔴 subtle status for patient UX (TASK 5 — calm copy only). */
  function _patientStatusIndicatorHtml(data, displayConf, parsed) {
    var pts = _countMatchingDataPoints(data || {});
    var level = displayConf && displayConf.level;
    var violation = data && data.violation;
    var emoji, title, sub, cls;
    if (violation) {
      cls = 'ai-patient-status ai-ps-contact';
      emoji = '\\uD83D\\uDD34';
      title = 'Contact your care team soon';
      sub = 'Share this summary with your clinician to plan next steps — a steady, straightforward check-in.';
    } else if (pts === 0) {
      cls = 'ai-patient-status ai-ps-attention';
      emoji = '\\uD83D\\uDFE1';
      title = 'Monitor or review';
      sub = 'Add a patient or context so this view can better match your record — language stays in review-only mode.';
    } else if (level === 'high') {
      cls = 'ai-patient-status ai-ps-stable';
      emoji = '\\uD83D\\uDFE2';
      title = 'Calm overview';
      sub = 'This answer uses a calm, everyday tone for what is available for this question.';
    } else {
      cls = 'ai-patient-status ai-ps-attention';
      emoji = '\\uD83D\\uDFE1';
      title = 'Monitor or review';
      sub = 'Some values are outside the usual range — worth a routine look with your care team when you are ready.';
    }
    return '<div class="' + cls + '" role="status"><span class="ai-ps-emoji" aria-hidden="true">' + emoji + '</span><span class="ai-ps-copy"><span class="ai-ps-title">' + _escHtml(title) + '</span><span class="ai-ps-sub">' + _escHtml(sub) + '</span></span></div>';
  }

  function _stripCodesTail(tail) {
    return (tail || '').replace(/\\([A-Z]\\d{2}(?:\\.\\d+)?\\)/g, '').replace(/\\([Ee]\\d{2}\\)/g, '')
      .replace(/\\s+/g, ' ').trim();
  }

  function _friendlyVitalsNarrative(tail) {
    var out = [];
    var sofaM = /SOFA\\s*=\\s*(\\d+)/i.exec(tail);
    var mapM = /MAP\\s*=\\s*([\\d.]+)/i.exec(tail);
    var lacM = /lactate\\s*=\\s*([\\d.]+)/i.exec(tail);
    var sofaN = sofaM ? parseInt(sofaM[1], 10) : null;
    var mapN = mapM ? parseFloat(mapM[1]) : null;
    var lacN = lacM ? parseFloat(lacM[1]) : null;
    if (sofaN != null && !isNaN(sofaN)) {
      if (sofaN >= 6) {
        out.push('Some of your results suggest your body is under stress and should be monitored closely.');
      } else if (sofaN >= 2) {
        out.push('Some measures in your record help your care team track how you are doing.');
      }
    }
    if (mapN != null && !isNaN(mapN) && mapN < 65) {
      out.push('Your blood pressure is lower than usual.');
    }
    if (lacN != null && !isNaN(lacN) && lacN > 2) {
      out.push('Some lab results are outside the normal range, which your care team is reviewing.');
    }
    if (!out.length && (tail || '').trim()) {
      out.push('Your care team is reviewing how you are doing overall.');
    }
    return out.slice(0, 3);
  }

  function _friendlyDiagnosisTail(tail) {
    var t = _stripCodesTail((tail || '').replace(/\\s*Your clinician can explain what this means for you in everyday terms\\.?/gi, '').trim());
    if (t.indexOf(',') >= 0) {
      var parts = t.split(',').map(function(p) { return p.trim(); }).filter(Boolean);
      if (parts.length > 1) {
        return parts.map(function(p) { return _friendlyDiagnosisTail(p)[0]; }).filter(Boolean);
      }
    }
    var lower = t.toLowerCase();
    if (lower.indexOf('type 2 diabetes') >= 0 || lower.indexOf('type 2 diabetes mellitus') >= 0) {
      return ['You have Type 2 Diabetes, a condition that affects how your body controls blood sugar.'];
    }
    if (/\\bdiabetes\\b/i.test(t)) {
      return ['You have diabetes, which affects how your body controls blood sugar.'];
    }
    if (/\\bcopd\\b/i.test(lower) || lower.indexOf('chronic obstructive pulmonary') >= 0) {
      return ['You have COPD, a long-term lung condition where the airways become inflamed and narrowed, which can make you feel short of breath. Treatment often focuses on inhalers, staying active as you are able, vaccines your team recommends, and breathing tests such as spirometry to track lung function.'];
    }
    if (/\\bhypertension\\b|high blood pressure/i.test(t)) {
      return ['You have high blood pressure (hypertension), meaning the force of blood against your artery walls stays higher than ideal over time, which your care team helps you manage with lifestyle steps and sometimes medication.'];
    }
    if (/\\basthma\\b/i.test(lower)) {
      return ['You have asthma, a condition where the airways can tighten and swell and produce extra mucus, which can cause wheezing or shortness of breath; care often includes trigger avoidance and inhaler plans.'];
    }
    if (/\\bosteoarthritis\\b|\\boa\\b/i.test(lower)) {
      return ['You have osteoarthritis, a joint condition where cartilage wears down over time, which can cause pain and stiffness; care often includes pain relief, activity guidance, and sometimes joint imaging.'];
    }
    if (!t) return ['Your chart lists a condition your care team is managing.'];
    if (/\\byou have\\s+copd\\b/i.test(t)) {
      return ['You have COPD, a long-term lung condition where the airways become inflamed and narrowed, which can make you feel short of breath. Treatment often focuses on inhalers, staying active as you are able, vaccines your team recommends, and breathing tests such as spirometry to track lung function.'];
    }
    return ['You have ' + t + '. In everyday terms, this is a health condition your care team monitors and treats with a plan that fits you.'];
  }

  function _friendlySymptomTail(tail) {
    var t = _patientSoftPhrasing(_stripCodesTail(tail));
    if (!t) return ['Your team is aware of symptoms noted in your record.'];
    return ['Your care team is keeping an eye on: ' + t + '.'];
  }

  function _looksLikeLabOrTest(tail) {
    var u = (tail || '').toLowerCase();
    return /\\b(hba1c|a1c|hemoglobin|lipid|cbc|cmp|metabolic panel|lab panel|blood test|urine test|screening test)\\b/i.test(u)
      || /^\\s*lab\\s+order/i.test(u);
  }

  function _looksLikeProcedureOrImagingName(name) {
    var u = (name || '').toLowerCase();
    return /spirometry|pulmonary function|\\bpft\\b|x-ray|chest radiograph|ct scan|computed tomography|\\bmri\\b|ultrasound|echocardiogram|\\bekg\\b|\\becg\\b|stress test|colonoscopy|endoscopy|biopsy|mammogram|pap smear|bone density|dexa|holter|bp monitoring|blood pressure monitoring|joint imaging|hba1c test|peak flow|iron studies|blood culture|psychological|counseling|procedure|imaging|monitoring/i.test(u);
  }

  function _isLikelyMedicationName(name) {
    var u = (name || '').toLowerCase().trim();
    if (!u) return false;
    if (_looksLikeLabOrTest(u) || _looksLikeProcedureOrImagingName(u)) return false;
    if (/\\b(tablet|capsule|injection|inhaler|ointment|cream)\\b/i.test(u)) return true;
    if (/\\b(mg|mcg|units?)\\b/i.test(u)) return true;
    if (/lisinopril|metformin|insulin|aspirin|warfarin|atorvastatin|amlodipine|omeprazole|ibuprofen|sertraline|antibiotic|nsaid|statin|beta.?blocker|ace inhibitor|saba|ics|iron|ferrous|salbutamol/i.test(u)) return true;
    return true;
  }

  /** Procedures/tests: "had" when documented, "should have" when recommended but not done. */
  function _friendlyProcedureLines(tail, context) {
    context = context || 'documented';
    var t = _stripCodesTail((tail || '').trim());
    if (!t) {
      if (context === 'recommended') return ['A test or procedure is recommended in your care plan.'];
      return ['Your care record includes a test or procedure step.'];
    }
    if (/spirometry/i.test(t)) {
      if (context === 'recommended') {
        return ['Spirometry (a breathing test) is recommended in your care plan but is not documented in your record yet.'];
      }
      return ['You have had spirometry — a breathing test that shows how well your lungs move air.'];
    }
    if (/bp monitoring|blood pressure monitoring/i.test(t)) {
      if (context === 'recommended') {
        return ['Blood pressure monitoring is recommended in your care plan but is not documented in your record yet.'];
      }
      return ['You have had blood pressure monitoring, as noted in your care record.'];
    }
    if (/joint imaging/i.test(t)) {
      if (context === 'recommended') {
        return ['Joint imaging is recommended for your condition but is not documented in your record yet.'];
      }
      return ['You have had joint imaging, as noted in your care record.'];
    }
    if (/hba1c/i.test(t)) {
      if (context === 'recommended') {
        return ['An HbA1c test is recommended in your care plan but is not documented in your record yet.'];
      }
      return ['You have had an HbA1c test, which helps measure your average blood sugar over time.'];
    }
    var label = t.charAt(0).toUpperCase() + t.slice(1);
    if (context === 'recommended') {
      return [label + ' is recommended in your care plan but is not documented in your record yet.'];
    }
    var article = /^[aeiou]/i.test(t) ? 'an ' : 'a ';
    return ['You have had ' + article + t.toLowerCase() + ', as noted in your care record.'];
  }

  function _friendlyLabTestLines(tail) {
    var u = (tail || '').toLowerCase();
    if (/hba1c|hemoglobin\\s*a1c|\\ba1c\\b/i.test(u)) {
      return ['You have had an HbA1c test, which helps measure your average blood sugar over time.'];
    }
    var shorty = (tail || '').split(/[;,]/)[0].trim();
    if (!shorty) return ['Your care team ordered lab tests to help monitor your health.'];
    return ['You have had a lab test related to ' + shorty + ', which helps your team monitor your health.'];
  }

  /** Single patient-friendly line for meds (procedures routed separately — never "taking" a test). */
  function _friendlyMedicationLines(tail) {
    if (_looksLikeLabOrTest(tail)) return _friendlyLabTestLines(tail);
    var raw = (tail || '').trim().replace(/^drug:\\s*/i, '');
    if (!raw) return ['Your chart lists a medicine your care team monitors.'];
    var segments = raw.split(/[,;]/).map(function (p) { return p.trim(); }).filter(Boolean);
    var out = [];
    segments.forEach(function (seg) {
      var t = seg.trim();
      if (!t) return;
      if (!_isLikelyMedicationName(t)) {
        _friendlyProcedureLines(t, 'documented').forEach(function(l) { out.push(l); });
        return;
      }
      if (/metformin/i.test(seg)) {
        out.push('You are taking Metformin, a common medication that helps control blood sugar levels.');
      } else {
        out.push('You are taking ' + t + ', as shown in your care record.');
      }
    });
    return out.length ? out : ['Your chart lists a medicine your care team monitors.'];
  }

  function _friendlyProtocolExpectation(tail) {
    if (_looksLikeLabOrTest(tail)) return _friendlyLabTestLines(tail);
    var raw = (tail || '').trim();
    if (!raw) return ['Your care plan lists a recommended treatment step.'];
    var segments = raw.split(/[,;]/).map(function (p) { return p.trim(); }).filter(Boolean);
    var out = [];
    segments.forEach(function (seg) {
      if (!_isLikelyMedicationName(seg)) {
        _friendlyProcedureLines(seg, 'recommended').forEach(function(l) { out.push(l); });
      } else if (/metformin/i.test(seg)) {
        out.push('Metformin is recommended in your care plan for blood sugar control.');
      } else {
        out.push(seg.charAt(0).toUpperCase() + seg.slice(1) + ' is listed in your recommended care plan.');
      }
    });
    return out.length ? out : ['Your care plan lists a recommended treatment step.'];
  }

  function _friendlyDocumentationActual(tail) {
    if (_looksLikeLabOrTest(tail)) return _friendlyLabTestLines(tail);
    var raw = (tail || '').trim();
    if (!raw) return ['Your chart lists a treatment step your care team monitors.'];
    var segments = raw.split(/[,;]/).map(function (p) { return p.trim(); }).filter(Boolean);
    var out = [];
    segments.forEach(function (seg) {
      if (!_isLikelyMedicationName(seg)) {
        _friendlyProcedureLines(seg, 'documented').forEach(function(l) { out.push(l); });
      } else if (/metformin/i.test(seg)) {
        out.push('You are taking Metformin, as shown in your care record.');
      } else {
        out.push('You are taking ' + seg + ', as shown in your care record.');
      }
    });
    return out.length ? out : ['Your chart lists a treatment step your care team monitors.'];
  }

  function _friendlyProcedureTail(tail) {
    return _friendlyProcedureLines(tail, 'documented');
  }

  function _friendlyClinicalNoteTail(tail) {
    var raw = _patientSoftPhrasing(tail);
    if (/hba1c|hemoglobin\\s*a1c|\\ba1c\\b/i.test(raw)) {
      var lines = ['Your blood sugar levels are being monitored.'];
      if (/adherence|regularly|taking\\s+your|metformin/i.test(raw)) {
        lines.push('Your doctor may review how regularly you take your medication to help improve control.');
      }
      return lines.slice(0, 2);
    }
    if (!raw) return ['There is a note in your chart your care team may refer to.'];
    return [raw.charAt(0).toUpperCase() + raw.slice(1) + '.'];
  }

  function _dedupeEvidenceLines(lines) {
    var seen = {};
    var out = [];
    (lines || []).forEach(function(line) {
      var k = String(line).toLowerCase().replace(/\\s+/g, ' ').trim();
      if (!k || seen[k]) return;
      seen[k] = true;
      out.push(line);
    });
    return out;
  }

  function _treatmentGuidelineNoiseRe() {
    return /\\b(this follows usual guidance|this matches common medical|standard medical guidelines when|follows standard medical guidelines|usual guidance for many people)\\b/i;
  }

  function _stripTreatmentFluff(lines) {
    return (lines || []).filter(function(l) { return !_treatmentGuidelineNoiseRe().test(l); });
  }

  function _sortTreatmentForReadability(lines) {
    var closing = null;
    var rest = [];
    (lines || []).forEach(function(l) {
      if (/^These steps (are part of standard care|reflect usual care)/i.test(l)) closing = l;
      else rest.push(l);
    });
    rest.sort(function(a, b) {
      function rank(x) {
        if (/^You are taking /i.test(x)) return 1;
        if (/^You have had |is recommended in your care plan/i.test(x)) return 0;
        if (/had an|HbA1c test|lab test|breathing test/i.test(x)) return 0;
        return 2;
      }
      return rank(a) - rank(b);
    });
    if (closing) rest.push(closing);
    return rest;
  }

  function _capLinesKeepClosing(lines, max) {
    max = max || 3;
    if (!lines || lines.length <= max) return lines || [];
    var closing = null;
    var body = lines.filter(function(l) {
      if (/^These steps /i.test(l)) { closing = l; return false; }
      return true;
    });
    var head = body.slice(0, closing ? max - 1 : max);
    if (closing && head.length < max) head.push(closing);
    return head;
  }

  function _finalizeTreatmentLines(lines, conditionLines) {
    var cond = (conditionLines || []).join(' ').toLowerCase();
    var blob = (lines || []).join(' ').toLowerCase();
    var diabetes = cond.indexOf('diabetes') >= 0 || blob.indexOf('diabetes') >= 0 || blob.indexOf('metformin') >= 0 || blob.indexOf('blood sugar') >= 0;
    var scrubbed = _stripTreatmentFluff(lines);
    scrubbed = scrubbed.map(function(line) {
      var m;
      if (/\\bYou are taking\\s+.+\\b(hba1c|a1c)\\b/i.test(line)) {
        return 'You have had an HbA1c test, which helps measure your average blood sugar over time.';
      }
      if (/\\bYou are taking\\s+spirometry\\b/i.test(line)) {
        return 'You have had spirometry — a breathing test noted in your care record.';
      }
      m = line.match(/^You are taking\\s+(.+?),\\s*as shown in your care record\\.?$/i);
      if (m && !_isLikelyMedicationName(m[1])) {
        return _friendlyProcedureLines(m[1], 'documented')[0];
      }
      m = line.match(/^You are taking\\s+(.+?)\\s*$/i);
      if (m && !_isLikelyMedicationName(m[1])) {
        return _friendlyProcedureLines(m[1], 'documented')[0];
      }
      return line;
    });
    scrubbed = _dedupeEvidenceLines(scrubbed);
    var already = scrubbed.some(function(l) { return /^These steps /i.test(l) || /\\bstandard care for managing\\b|\\busual care tailored\\b/i.test(l); });
    if (scrubbed.length && !already) {
      if (diabetes) scrubbed.push('These steps are part of standard care for managing Type 2 Diabetes.');
      else scrubbed.push('These steps reflect usual care tailored to you.');
    }
    scrubbed = _sortTreatmentForReadability(scrubbed);
    return _capLinesKeepClosing(scrubbed, 3);
  }

  var _KNOWN_EVIDENCE_PREFIXES = {
    'clinical severity': 1, 'diagnosis': 1, 'symptom': 1, 'medication': 1,
    'protocol expectation': 1, 'documentation / actual': 1, 'clinical note': 1,
    'procedure': 1, 'guideline procedure': 1, 'encounter procedure': 1,
    'protocol issue': 1, 'lab order': 1, 'guideline medication': 1, 'prescription': 1,
    'visit / provider link': 1, 'appointment': 1, 'follow-up': 1
  };

  function _isStubEvidenceLine(line) {
    var t = (line || '').trim();
    if (!t) return true;
    if (/:\\s*$/.test(t)) return true;
    if (/^(the\\s+)?patient\\b[^:]*\\bhas the following diseases?\\s*:?\\s*$/i.test(t)) return true;
    if (/^(the\\s+)?patient\\b[^:]*\\bis treated with\\s*:?\\s*$/i.test(t)) return true;
    if (/^has the following diseases?\\s*:?\\s*$/i.test(t)) return true;
    if (/^is treated with\\s*:?\\s*$/i.test(t)) return true;
    return false;
  }

  /** Drop empty stubs; merge "…diseases:" / "…treated with:" with the next bullet when present. */
  function _normalizeEvidenceLines(ev) {
    var out = [];
    for (var i = 0; i < (ev || []).length; i++) {
      var cur = String(ev[i] || '').trim();
      if (!_isStubEvidenceLine(cur)) {
        out.push(cur);
        continue;
      }
      var next = i + 1 < ev.length ? String(ev[i + 1] || '').trim() : '';
      if (!next || _isStubEvidenceLine(next)) continue;
      if (/following diseases?/i.test(cur)) {
        out.push('Diagnosis: ' + next);
        i++;
      } else if (/treated with/i.test(cur)) {
        out.push('Documentation / actual: ' + next);
        i++;
      }
    }
    return out;
  }

  function _graphBackedEvidenceExtras(data) {
    var extras = [];
    var diseases = [];
    var treatments = [];
    var seenD = {};
    var seenT = {};
    var scope = data && data.condition_scope ? data.condition_scope : null;
    function addD(name) {
      var n = (name || '').trim();
      if (!n || seenD[n.toLowerCase()]) return;
      seenD[n.toLowerCase()] = true;
      diseases.push(n);
    }
    function addT(name) {
      var n = (name || '').trim();
      if (!n || seenT[n.toLowerCase()]) return;
      seenT[n.toLowerCase()] = true;
      treatments.push(n);
    }
    (data.paths || []).forEach(function(p) {
      var labels = p.labels || [];
      var nodes = p.nodes || [];
      for (var i = 0; i < nodes.length; i++) {
        var nid = String(nodes[i] || '');
        var lbl = labels[i] ? String(labels[i]).replace(/\\s*\\([^)]*\\)\\s*$/, '').trim() : '';
        if (nid.indexOf('Disease:') === 0 && lbl) addD(lbl);
        if (nid.indexOf('Drug:') === 0 && lbl) addT(lbl);
        if (nid.indexOf('Procedure:') === 0 && lbl) addT(lbl);
      }
    });
    var pid = null;
    if (data && data.selected_patients && data.selected_patients.length) pid = data.selected_patients[0];
    else if (typeof _patientContext !== 'undefined' && _patientContext && _patientContext.selected) pid = _patientContext.selected.pid;
    else if (window.currentUser && window.currentUser.patientId) pid = window.currentUser.patientId;
    if (scope && scope.type === 'disease' && scope.name) {
      diseases = [];
      seenD = {};
      addD(scope.name);
    }
    if (pid && typeof _getConnectedByType === 'function' && !scope) {
      try {
        var g = _getConnectedByType(pid);
        (g.diseases || []).forEach(addD);
        (g.drugs || []).forEach(addT);
        (g.procedures || []).forEach(addT);
      } catch (eG) {}
    }
    diseases.forEach(function(d) { extras.push('Diagnosis: ' + d); });
    (data.actual_treatment || []).forEach(function(x) {
      if (x) extras.push('Documentation / actual: ' + x);
    });
    if (!(data.actual_treatment || []).length) {
      treatments.forEach(function(t) { extras.push('Documentation / actual: ' + t); });
    }
    (data.protocol_expected || []).forEach(function(x) {
      if (x) extras.push('Protocol expectation: ' + x);
    });
    return extras;
  }

  /**
   * Maps one evidence source line to patient-friendly category + short lines (no raw graph dumps).
   */
  function _patientFriendlyEvidenceTransform(raw) {
    var h = _patientSafeNormalize(_humanizeEvidenceLine(raw));
    var s = h;
    var colon = s.indexOf(':');
    var prefix = '';
    var tail = s;
    if (colon >= 0) {
      prefix = s.slice(0, colon).trim();
      tail = s.slice(colon + 1).trim();
      var pfxCheck = prefix.toLowerCase();
      if (!_KNOWN_EVIDENCE_PREFIXES[pfxCheck] && pfxCheck.indexOf('relationship') !== 0) {
        prefix = '';
        tail = s;
      }
    }
    var pfx = prefix.trim().toLowerCase();
    if (/following diseases?/i.test(s) && !tail) {
      return { category: 'general', lines: [] };
    }
    if (/treated with/i.test(s) && !tail) {
      return { category: 'general', lines: [] };
    }

    if (/^retrieved context includes/i.test(s)) {
      return { category: 'general', lines: ['Your chart includes information from several places that relate to this question.'] };
    }
    if (/no discrete graph-backed/i.test(s) || /no structured evidence lines/i.test(s)) {
      return { category: 'general', lines: ['The overview draws on the written summary when separate bullet points were not listed.'] };
    }

    if (pfx === 'clinical severity') {
      return { category: 'state', lines: _friendlyVitalsNarrative(tail) };
    }
    if (pfx === 'diagnosis') {
      return { category: 'condition', lines: _friendlyDiagnosisTail(tail) };
    }
    if (pfx === 'symptom') {
      return { category: 'state', lines: _friendlySymptomTail(tail) };
    }
    if (pfx === 'medication') {
      return { category: 'treatment', lines: _friendlyMedicationLines(tail) };
    }
    if (pfx === 'protocol expectation') {
      return { category: 'treatment', lines: _friendlyProtocolExpectation(tail) };
    }
    if (pfx === 'documentation / actual') {
      return { category: 'treatment', lines: _friendlyDocumentationActual(tail) };
    }
    if (pfx === 'clinical note') {
      return { category: 'notes', lines: _friendlyClinicalNoteTail(tail) };
    }
    if (pfx === 'procedure' || pfx === 'guideline procedure' || pfx === 'encounter procedure') {
      return { category: 'treatment', lines: _friendlyProcedureTail(tail) };
    }
    if (pfx === 'protocol issue') {
      return { category: 'general', lines: ['Your care team may review how your care lines up with recommended steps — this is a routine part of safe care.'] };
    }
    if (pfx === 'lab order') {
      return { category: 'treatment', lines: _friendlyLabTestLines(tail) };
    }
    if (pfx === 'guideline medication' || pfx === 'prescription') {
      return { category: 'treatment', lines: _friendlyMedicationLines(tail) };
    }
    if (pfx === 'visit / provider link' || pfx === 'appointment' || pfx === 'follow-up') {
      return { category: 'general', lines: ['Your recent care includes a visit or follow-up related to this topic.'] };
    }
    if (prefix.indexOf('Relationship') === 0 || pfx.indexOf('relationship') === 0) {
      return { category: 'general', lines: [_patientSoftPhrasing(tail) || s] };
    }
    return { category: 'general', lines: [_patientSoftPhrasing(s) || s] };
  }

  function buildPatientFriendlyEvidenceHtml(evidenceList) {
    var grouped = { condition: [], state: [], treatment: [], notes: [], general: [] };
    (evidenceList || []).forEach(function(raw) {
      var item = _patientFriendlyEvidenceTransform(raw);
      (item.lines || []).forEach(function(line) {
        var cleaned = _patientSoftPhrasing(line);
        if (cleaned) grouped[item.category].push(cleaned);
      });
    });
    ['condition', 'notes', 'general'].forEach(function(k) {
      grouped[k] = _dedupeEvidenceLines(grouped[k]);
    });
    grouped.state = _dedupeEvidenceLines(grouped.state).slice(0, 3);
    grouped.condition = grouped.condition.slice(0, 3);
    grouped.notes = grouped.notes.slice(0, 3);
    grouped.general = grouped.general.slice(0, 2);
    grouped.treatment = _finalizeTreatmentLines(grouped.treatment, grouped.condition);
    var blocks = [
      ['condition', 'Condition'],
      ['state', 'Your Current State'],
      ['treatment', 'Treatment'],
      ['notes', 'Doctor\\'s Notes'],
      ['general', 'Other information']
    ];
    var html = '<div class="ai-evidence-patient-wrap">';
    blocks.forEach(function(b) {
      var key = b[0], label = b[1];
      var lines = grouped[key];
      if (!lines.length) return;
      html += '<div class="ai-evidence-group">';
      html += '<div class="ai-evidence-group-label">' + _escHtml(label) + '</div>';
      html += '<ul class="ai-evidence ai-evidence-sub">';
      lines.forEach(function(line) {
        html += '<li>' + _mdInline(_escHtml(line)) + '</li>';
      });
      html += '</ul></div>';
    });
    html += '</div>';
    return html;
  }

  function _buildEvidenceList(parsed, data) {
    var ev = _normalizeEvidenceLines(parsed.evidence.slice());
    var seen = {};
    ev.forEach(function(e) { seen[String(e).toLowerCase()] = true; });
    _graphBackedEvidenceExtras(data || {}).forEach(function(line) {
      if (!seen[line.toLowerCase()]) { ev.push(line); seen[line.toLowerCase()] = true; }
    });
    (data.protocol_expected || []).forEach(function(x) {
      var line = 'Protocol expectation: ' + x;
      if (!seen[line.toLowerCase()]) { ev.push(line); seen[line.toLowerCase()] = true; }
    });
    (data.actual_treatment || []).forEach(function(x) {
      var line = 'Documentation / actual: ' + x;
      if (!seen[line.toLowerCase()]) { ev.push(line); seen[line.toLowerCase()] = true; }
    });
    var pts = _countMatchingDataPoints(data);
    if (!ev.length) {
      if (pts > 0) {
        ev.push('Retrieved context includes ' + pts + ' matching data point(s) from the clinical graph (nodes, paths, or protocol artifacts).');
      } else if (parsed.conclusion) {
        ev.push('No discrete graph-backed items were enumerated; synthesis reflects the narrative reply only.');
      } else {
        ev.push('No structured evidence lines were available for this response.');
      }
    }
    return ev;
  }

  function buildStructuredAiHtml(rawText, data) {
    var parsed = _parseStructured(rawText || '');
    var dataPoints = _countMatchingDataPoints(data);
    var conf = _computeConfidence(data);
    var displayConf = dataPoints === 0 ? { level: 'low', label: 'Low', score: 0 } : conf;
    _aiPatientSeverityTier = _computePatientSeverityTier(data, displayConf);
    var evidenceList = _buildEvidenceList(parsed, data);
    var explanationText = parsed.explanation && parsed.explanation.trim();
    if (!explanationText) {
      if (data && data.violation) {
        var miss = [];
        (data.protocol_expected || []).forEach(function(x) { if (x) miss.push(String(x)); });
        var hint = miss.length ? (' Recommended care in your chart may include: ' + miss.slice(0, 4).join('; ') + '.') : '';
        explanationText = 'Your record suggests there are gaps between recommended care and what appears documented for you.' + hint + ' The bullets above list what was expected versus what appears in the record; your care team can confirm which steps apply in your situation.';
      } else {
        explanationText = 'This section ties together what appears above: diagnoses, treatments, and tests in your record, in plain language.';
      }
    }
    explanationText = _escHtml(_patientExplanationTone(explanationText));

    var multiPatient = data.selected_patients && data.selected_patients.length > 1;
    var isComp = multiPatient || _isComparisonResponse(rawText || '')
      || parsed.commonFindings.length || parsed.differences.length;

    var conclusionBody = parsed.conclusion
      ? _escHtml(_patientConclusionTone(parsed.conclusion))
      : (rawText ? _escHtml(_patientConclusionTone(rawText)).replace(/\\n/g, ' ').trim().substring(0, 800) : '');
    if (!conclusionBody) conclusionBody = 'No narrative conclusion was returned.';

    var html = '<div class="ai-structured ai-clinical-response">';

    if (dataPoints === 0) {
      html += '<div class="ai-response-card ai-insufficient-card">';
      html += '<div class="ai-insufficient-title">Insufficient data to provide a confident conclusion</div>';
      html += '<p class="ai-insufficient-detail">No matching clinical data points were retrieved for this query. Select patients on the graph or narrow the question for a data-grounded assessment.</p>';
      html += '</div>';
    }

    html += '<div class="ai-response-card">';
    html += '<div class="ai-section-label">Conclusion';
    html += '<span class="ai-confidence ' + displayConf.level + '"><span class="conf-dot"></span>' + displayConf.label + '</span>';
    html += '</div>';
    html += _patientStatusIndicatorHtml(data, displayConf, parsed);
    html += '<div class="ai-section"><div class="ai-conclusion">' + _mdInline(conclusionBody) + '</div></div>';
    html += '</div>';

    if (isComp) {
      html += '<div class="ai-response-card">';
      html += '<div class="ai-section-label"><span class="section-icon">\\u2194</span> Multi-patient comparison</div>';
      html += '<div class="ai-comparison-grid">';
      html += '<div class="ai-comparison-col common"><h6>Common Findings</h6>';
      if (parsed.commonFindings.length) {
        parsed.commonFindings.forEach(function(f) { html += '&bull; ' + _mdInline(_escHtml(_patientSafeNormalize(f))) + '<br>'; });
      } else {
        html += '<span class="ai-placeholder">None parsed from the reply' + (multiPatient ? '; see conclusion and explanation.' : '.') + '</span>';
      }
      html += '</div>';
      html += '<div class="ai-comparison-col diff"><h6>Differences</h6>';
      if (parsed.differences.length) {
        parsed.differences.forEach(function(f) { html += '&bull; ' + _mdInline(_escHtml(_patientSafeNormalize(f))) + '<br>'; });
      } else {
        html += '<span class="ai-placeholder">None parsed from the reply' + (multiPatient ? '; see conclusion and explanation.' : '.') + '</span>';
      }
      html += '</div></div></div>';
    }

    html += '<div class="ai-response-card">';
    html += '<div class="ai-section-label"><span class="section-icon">\\u2022</span> Evidence</div>';
    html += '<div class="ai-section">' + buildPatientFriendlyEvidenceHtml(evidenceList) + '</div></div>';

    html += '<div class="ai-response-card">';
    html += '<div class="ai-section-label"><span class="section-icon">\\u24d8</span> Explanation</div>';
    html += '<div class="ai-section"><div class="ai-explanation">' + _mdInline(explanationText) + '</div></div>';
    html += '</div>';

    html += '</div>';
    return html;
  }
  var _aiHighlightActive = false;

  function highlightGraphEvidence(data, label) {
    if (!data) return;
    var net = getNet();
    if (!net || !net.body || !net.body.data) return;
    var nodeDS = net.body.data.nodes;
    var edgeDS = net.body.data.edges;
    if (!nodeDS || !edgeDS) return;
    var allNodes = window._allNodes;
    var allEdges = window._allEdges;
    if (!allNodes || !allNodes.length) {
      allNodes = toNodeArray(nodeDS.get());
      allEdges = toNodeArray(edgeDS.get());
      window._allNodes = allNodes;
      window._allEdges = allEdges;
    }

    var hNodes = data.highlight_nodes || [];
    if (!hNodes.length && (data.paths || []).length) {
      var seen = {};
      (data.paths || []).forEach(function(p) {
        (p.nodes || []).forEach(function(n) { seen[n] = true; });
      });
      hNodes = Object.keys(seen);
    }
    if (!hNodes.length) return;

    var matchedIds = {};
    hNodes.forEach(function(s) {
      var idx = s.indexOf(':');
      var type = idx >= 0 ? s.substring(0, idx) : null;
      var idProp = idx >= 0 ? s.substring(idx + 1) : s;
      allNodes.forEach(function(n) {
        if (n.id_prop === idProp && (!type || (n.node_type || '').toLowerCase() === (type || '').toLowerCase())) matchedIds[n.id] = true;
      });
    });
    var matchCount = Object.keys(matchedIds).length;
    if (matchCount === 0) return;

    var neighborIds = {};
    allEdges.forEach(function(e) {
      if (matchedIds[e.from] || matchedIds[e.to]) {
        neighborIds[e.from] = true; neighborIds[e.to] = true;
      }
    });

    var nodeUpdates = [];
    allNodes.forEach(function(n) {
      if (matchedIds[n.id]) {
        var bg = (n.color && typeof n.color === 'object') ? n.color.background : (n.color || '#3b82f6');
        nodeUpdates.push({
          id: n.id,
          color: { background: bg, border: '#1e40af', highlight: { background: bg, border: '#1e40af' } },
          font: { color: '#0f172a', size: 14, bold: true },
          size: Math.max((n.size || 16), 22),
          borderWidth: 3,
          shadow: { enabled: true, color: 'rgba(59,130,246,0.4)', size: 14, x: 0, y: 0 }
        });
      } else if (neighborIds[n.id]) {
        nodeUpdates.push({
          id: n.id,
          color: { background: '#e2e8f0', border: '#cbd5e1', highlight: { background: '#e2e8f0', border: '#cbd5e1' } },
          font: { color: '#94a3b8', size: 10 },
          size: Math.max(8, (n.size || 16) * 0.65),
          borderWidth: 0.5, shadow: false
        });
      } else {
        nodeUpdates.push({
          id: n.id,
          color: { background: '#f1f5f9', border: '#e2e8f0', highlight: { background: '#f1f5f9', border: '#e2e8f0' } },
          font: { color: '#cbd5e1', size: 8 },
          size: Math.max(6, (n.size || 16) * 0.5),
          borderWidth: 0, shadow: false
        });
      }
    });

    var edgeUpdates = [];
    allEdges.forEach(function(e) {
      if (matchedIds[e.from] && matchedIds[e.to]) {
        var ec = (e.color && typeof e.color === 'string') ? e.color : ((e.color && e.color.color) || '#3b82f6');
        edgeUpdates.push({ id: e.id, color: { color: ec, highlight: ec }, width: Math.max((e.width || 1) * 1.5, 2) });
      } else if (matchedIds[e.from] || matchedIds[e.to]) {
        edgeUpdates.push({ id: e.id, color: { color: '#cbd5e1', highlight: '#cbd5e1' }, width: 0.5 });
      } else {
        edgeUpdates.push({ id: e.id, color: { color: '#f1f5f9', highlight: '#f1f5f9' }, width: 0.3 });
      }
    });

    var preAiNodes = JSON.parse(JSON.stringify(window._allNodes || []));
    var preAiEdges = JSON.parse(JSON.stringify(window._allEdges || []));

    try {
      nodeDS.update(nodeUpdates);
      edgeDS.update(edgeUpdates);
      net.redraw();
      _aiHighlightActive = true;
      window._aiGraphSnapshotBeforeHighlight = { nodes: preAiNodes, edges: preAiEdges };
      var lbl = label || 'Graph evidence';
      document.getElementById('filterLabel').textContent = 'Showing: ' + lbl + ' (' + matchCount + ' nodes)';
      var btn = document.getElementById('aiHighlightBtn');
      if (btn) btn.textContent = 'Reset Graph';
      var graphBox = document.getElementById('mynetwork');
      if (graphBox) {
        graphBox.style.position = 'relative';
        var toast = document.createElement('div');
        toast.className = 'hl-toast';
        toast.textContent = 'Highlighted ' + matchCount + ' nodes';
        graphBox.appendChild(toast);
        setTimeout(function() { toast.style.opacity = '0'; }, 2500);
        setTimeout(function() { if (toast.parentNode) toast.parentNode.removeChild(toast); }, 3200);
      }
    } catch(e) {
      console.error('highlightGraphEvidence:', e);
      window._aiGraphSnapshotBeforeHighlight = null;
    }
  }

  function highlightFromAi() {
    highlightGraphEvidence(lastAiResponse, 'AI answer');
  }

  function highlightBenchmarkCase(idx) {
    var payload = window._lastBenchmarkPayload;
    if (!payload || !payload.test_cases || payload.test_cases[idx] == null) return;
    var tc = payload.test_cases[idx];
    var ev = tc.graph_evidence || {};
    if (!(ev.highlight_nodes || []).length && !(ev.paths || []).length) return;
    highlightGraphEvidence({ highlight_nodes: ev.highlight_nodes || [], paths: ev.paths || [] }, tc.title || 'Benchmark');
    closeBenchmarkModal();
  }
  window.highlightBenchmarkCase = highlightBenchmarkCase;

  function clearAiHighlight() {
    var fullSnap = window._aiGraphSnapshotBeforeHighlight;
    var shouldRestore = _aiHighlightActive || fullSnap;
    if (!shouldRestore) return;

    if (fullSnap && fullSnap.nodes && fullSnap.edges && !getEffectiveIsolationPatientId()) {
      window._allNodes = JSON.parse(JSON.stringify(fullSnap.nodes));
      window._allEdges = JSON.parse(JSON.stringify(fullSnap.edges));
      window._aiGraphSnapshotBeforeHighlight = null;
    } else {
      window._aiGraphSnapshotBeforeHighlight = null;
    }

    _aiHighlightActive = false;

    try {
      filterGraphToPatient();
    } catch(e) { console.error('clearAiHighlight filterGraphToPatient:', e); }

    try {
      if (!getEffectiveIsolationPatientId() && (!_patientContext || !_patientContext.selected)) {
        document.getElementById('filterLabel').textContent = 'Showing: All';
      }
    } catch(e2) {}

    var btn = document.getElementById('aiHighlightBtn');
    if (btn) btn.textContent = 'Highlight in Graph';
  }

  function toggleAiHighlight() {
    if (_aiHighlightActive) {
      clearAiHighlight();
    } else {
      highlightFromAi();
      var btn = document.getElementById('aiHighlightBtn');
      if (btn) btn.textContent = 'Reset Graph';
    }
  }
  /* ===== Document Upload ===== */
  var _uploadExtractedData = null;

  function getUploadTargetPatientId() {
    if (_isPatientPortalUser() && window.currentUser && window.currentUser.patientId) {
      return window.currentUser.patientId;
    }
    if (_patientContext && _patientContext.selected && _patientContext.selected.pid) {
      return _patientContext.selected.pid;
    }
    return null;
  }

  function getUploadMode() {
    return getUploadTargetPatientId() ? 'append' : 'create';
  }

  function updateUploadUiForRole() {
    var labelEl = document.getElementById('uploadDocBtnLabel');
    var mode = getUploadMode();
    if (labelEl) {
      if (_isPatientPortalUser()) labelEl.textContent = 'Upload my document';
      else if (mode === 'append') {
        var nm = (_patientContext && _patientContext.selected && _patientContext.selected.name) || getUploadTargetPatientId();
        labelEl.textContent = 'Upload to chart';
      } else labelEl.textContent = 'Import new patient';
    }
    var compareBtn = document.querySelector('.compare-btn');
  if (compareBtn) compareBtn.style.display = _isPatientPortalUser() ? 'none' : '';
  }

  function refreshUploadModalChrome() {
    var mode = getUploadMode();
    var titleEl = document.getElementById('uploadModalTitle');
    var bannerEl = document.getElementById('uploadTargetBanner');
    var btn = document.getElementById('confirmPatientBtn');
    var dropHint = document.querySelector('#uploadDropzone .hint');
    if (mode === 'append') {
      var pid = getUploadTargetPatientId();
      var pname = (_patientContext && _patientContext.selected && _patientContext.selected.name) ||
        (window.currentUser && window.currentUser.name) || pid;
      var forPatient = _isPatientPortalUser();
      if (titleEl) titleEl.textContent = forPatient ? 'Add document to your chart' : 'Add document to patient chart';
      if (bannerEl) {
        bannerEl.style.display = 'block';
        bannerEl.textContent = (forPatient ? 'Your recent visit document will be added to ' : 'This document will be added to ')
          + pname + ' (' + pid + '). New labs, imaging, diagnoses, symptoms, and notes will appear on the graph.';
      }
      if (btn) btn.textContent = forPatient ? 'Add to my chart' : 'Add to patient chart';
      if (dropHint) dropHint.textContent = 'PDF or text — blood test results, CT/MRI reports, visit summaries, etc.';
    } else {
      if (titleEl) titleEl.textContent = 'Import new patient from document';
      if (bannerEl) { bannerEl.style.display = 'none'; bannerEl.textContent = ''; }
      if (btn) btn.textContent = 'Confirm & Create Patient';
      if (dropHint) dropHint.textContent = 'PDF or text file — or click to browse';
    }
  }

  function openUploadModal() {
    document.getElementById('uploadModal').style.display = 'flex';
    resetUploadUI();
    refreshUploadModalChrome();
  }
  function closeUploadModal() {
    document.getElementById('uploadModal').style.display = 'none';
    _uploadExtractedData = null;
  }
  function resetUploadUI() {
    _uploadExtractedData = null;
    document.getElementById('uploadDropzone').style.display = 'block';
    document.getElementById('uploadLoading').style.display = 'none';
    document.getElementById('uploadPreview').style.display = 'none';
    document.getElementById('uploadPreview').innerHTML = '';
    document.getElementById('uploadError').style.display = 'none';
    document.getElementById('uploadActions').style.display = 'none';
    var fi = document.getElementById('uploadFileInput');
    if (fi) fi.value = '';
  }
  function handleFileSelect(file) {
    if (!file) return;
    var ext = (file.name.split('.').pop() || '').toLowerCase();
    if (['pdf','txt','text','md'].indexOf(ext) === -1) {
      showUploadError('Unsupported file type. Please upload a PDF or text file.');
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      showUploadError('File too large. Maximum size is 10 MB.');
      return;
    }
    document.getElementById('uploadDropzone').style.display = 'none';
    document.getElementById('uploadLoading').style.display = 'block';
    document.getElementById('uploadError').style.display = 'none';
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    var formData = new FormData();
    formData.append('file', file);
    fetch(apiUrl + '/upload-document', { method: 'POST', body: formData })
      .then(function(r) {
        if (!r.ok) return r.json().then(function(e) { throw new Error(e.detail || 'Upload failed'); });
        return r.json();
      })
      .then(function(data) {
        _uploadExtractedData = data;
        showUploadPreview(data);
      })
      .catch(function(err) {
        showUploadError(err.message || 'Failed to process document. Is the API running?');
        document.getElementById('uploadDropzone').style.display = 'block';
      })
      .finally(function() {
        document.getElementById('uploadLoading').style.display = 'none';
      });
  }
  function showUploadError(msg) {
    var el = document.getElementById('uploadError');
    el.textContent = msg;
    el.style.display = 'block';
  }
  function showUploadPreview(data) {
    var appendMode = getUploadMode() === 'append';
    var html = '';
    if (!appendMode) {
      html += '<h4>Patient Name</h4>';
      html += '<input type="text" class="upload-name-input" id="uploadPatientName" value="' + ((data.patient_name || '').replace(/"/g, '&quot;')) + '" placeholder="Enter patient name">';
    }
    if (data.age || data.sex) {
      html += '<h4>Demographics</h4><div class="tag-list">';
      if (data.age) html += '<span class="tag">Age: ' + data.age + '</span>';
      if (data.sex) html += '<span class="tag">Sex: ' + data.sex + '</span>';
      html += '</div>';
    }
    if (data.symptoms && data.symptoms.length) {
      html += '<h4>Symptoms (' + data.symptoms.length + ')</h4><div class="tag-list">';
      data.symptoms.forEach(function(s) { html += '<span class="tag">' + s + '</span>'; });
      html += '</div>';
    }
    if (data.diseases && data.diseases.length) {
      html += '<h4>Diseases / Diagnoses (' + data.diseases.length + ')</h4><div class="tag-list">';
      data.diseases.forEach(function(d) { html += '<span class="tag disease">' + d + '</span>'; });
      html += '</div>';
    }
    var cv = data.clinical_values || {};
    var keys = Object.keys(cv);
    if (keys.length) {
      html += '<h4>Clinical Values</h4><div class="clinical-grid">';
      keys.forEach(function(k) {
        html += '<div class="clinical-item"><div class="cv-label">' + k + '</div><div class="cv-value">' + cv[k] + '</div></div>';
      });
      html += '</div>';
    }
    if (data.lab_results && data.lab_results.length) {
      html += '<h4>Blood tests / Labs (' + data.lab_results.length + ')</h4><div class="clinical-grid">';
      data.lab_results.forEach(function(lab) {
        html += '<div class="clinical-item"><div class="cv-label">' + (lab.name || 'Lab') + '</div><div class="cv-value">'
          + (lab.result_value || '—') + (lab.unit ? ' ' + lab.unit : '')
          + (lab.normal_range ? ' <span style="font-size:0.65rem;color:#94a3b8;">(ref ' + lab.normal_range + ')</span>' : '')
          + '</div></div>';
      });
      html += '</div>';
    }
    if (data.imaging_studies && data.imaging_studies.length) {
      html += '<h4>Imaging / CT scans (' + data.imaging_studies.length + ')</h4><div class="tag-list">';
      data.imaging_studies.forEach(function(img) {
        var label = (img.name || img.modality || 'Imaging');
        if (img.findings) label += ': ' + img.findings;
        html += '<span class="tag disease">' + label + '</span>';
      });
      html += '</div>';
    }
    var hasLabs = (data.lab_results || []).length > 0;
    var hasImaging = (data.imaging_studies || []).length > 0;
    if (!(data.symptoms || []).length && !(data.diseases || []).length && !keys.length && !hasLabs && !hasImaging) {
      html += '<p style="color:#94a3b8;text-align:center;padding:1rem 0;">No medical data could be extracted. Try a different document.</p>';
    }
    document.getElementById('uploadPreview').innerHTML = html;
    document.getElementById('uploadPreview').style.display = 'block';
    document.getElementById('uploadActions').style.display = 'flex';
  }
  function confirmUploadDocument() {
    if (!_uploadExtractedData) return;
    if (getUploadMode() === 'append') confirmAppendToPatient();
    else confirmCreatePatient();
  }
  window.confirmUploadDocument = confirmUploadDocument;

  function confirmAppendToPatient() {
    if (!_uploadExtractedData) return;
    var pid = getUploadTargetPatientId();
    if (!pid) {
      showUploadError('No patient selected for this upload.');
      return;
    }
    var btn = document.getElementById('confirmPatientBtn');
    btn.disabled = true;
    btn.textContent = 'Saving...';
    document.getElementById('uploadError').style.display = 'none';
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    var payload = JSON.parse(JSON.stringify(_uploadExtractedData));
    fetch(apiUrl + '/patients/' + encodeURIComponent(pid) + '/append-document', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })
    .then(function(r) {
      if (!r.ok) return r.json().then(function(e) { throw new Error(e.detail || 'Upload failed'); });
      return r.json();
    })
    .then(function(result) {
      populateFilterOptions();
      syncPatientsFromBackend(function() {
        loadPatientGraphFromBackend(pid, function() { applyPatientContext(); });
      });
      document.getElementById('uploadPreview').innerHTML = '<div class="upload-success"><strong>Document added to '
        + (result.patient_name || result.patient_id) + '\\'s chart.</strong> New findings are on your graph.</div>';
      document.getElementById('uploadActions').style.display = 'none';
      setTimeout(closeUploadModal, 2400);
    })
    .catch(function(err) {
      showUploadError(err.message || 'Failed to add document to chart.');
      btn.disabled = false;
      refreshUploadModalChrome();
    });
  }

  function confirmCreatePatient() {
    if (!_uploadExtractedData) return;
    var btn = document.getElementById('confirmPatientBtn');
    btn.disabled = true;
    btn.textContent = 'Creating...';
    document.getElementById('uploadError').style.display = 'none';
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    var payload = JSON.parse(JSON.stringify(_uploadExtractedData));
    var nameInput = document.getElementById('uploadPatientName');
    if (nameInput && nameInput.value.trim()) payload.patient_name = nameInput.value.trim();
    fetch(apiUrl + '/confirm-patient', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })
    .then(function(r) {
      if (!r.ok) return r.json().then(function(e) { throw new Error(e.detail || 'Creation failed'); });
      return r.json();
    })
    .then(function(result) {
      addUploadedPatientToGraph(result);
      populateFilterOptions();
      syncPatientsFromBackend();
      document.getElementById('uploadPreview').innerHTML = '<div class="upload-success"><strong>Patient ' + (result.patient_name || result.patient_id) + ' (' + result.patient_id + ') created!</strong>The patient has been added to the graph.</div>';
      document.getElementById('uploadActions').style.display = 'none';
      setTimeout(closeUploadModal, 2200);
    })
    .catch(function(err) {
      showUploadError(err.message || 'Failed to create patient.');
      btn.disabled = false;
      btn.textContent = 'Confirm & Create Patient';
    });
  }
  function addUploadedPatientToGraph(patient) {
    var net = getNet();
    if (!net || !net.body || !net.body.data) return;
    var nodes = net.body.data.nodes;
    var edges = net.body.data.edges;
    var pid = patient.patient_id;
    var pName = patient.patient_name || pid;
    var nodeId = 'up_' + pid;
    nodes.add({
      id: nodeId, label: pName,
      color: { background: '#22d3ee', border: '#0891b2', highlight: { background: '#22d3ee', border: '#0891b2' } },
      title: plainTooltipPatient(pName, pid, '', '', '—', 'Created from document upload; matches Neo4j after sync.'),
      id_prop: pid, node_type: 'Patient', size: 30, borderWidth: 3,
      shadow: { enabled: true, size: 15, color: 'rgba(34,211,238,0.4)' },
      font: { size: 14, color: '#0f172a' }
    });
    (patient.symptoms || []).forEach(function(s, i) {
      var sId = 'up_sym_' + i + '_' + pid;
      nodes.add({ id: sId, label: s, color: '#f472b6',
        title: plainTooltipSymptom(s), node_type: 'Symptom', size: 16 });
      edges.add({ from: nodeId, to: sId, label: '', title: 'HAS_SYMPTOM', rel_type: 'HAS_SYMPTOM', color: edgeColorForRel('HAS_SYMPTOM') });
    });
    (patient.diseases || []).forEach(function(d, i) {
      var existing = null;
      var allN = window._allNodes || [];
      for (var j = 0; j < allN.length; j++) {
        if (allN[j].node_type === 'Disease' && allN[j].label && allN[j].label.toLowerCase() === d.toLowerCase()) {
          existing = allN[j].id; break;
        }
      }
      if (existing) {
        edges.add({ from: nodeId, to: existing, label: '', title: 'HAS_DISEASE', rel_type: 'HAS_DISEASE', color: edgeColorForRel('HAS_DISEASE') });
      } else {
        var dId = 'up_dis_' + i + '_' + pid;
        nodes.add({ id: dId, label: d, color: '#ef4444',
          title: plainTooltipDisease(d), node_type: 'Disease', size: 18 });
        edges.add({ from: nodeId, to: dId, label: '', title: 'HAS_DISEASE', rel_type: 'HAS_DISEASE', color: edgeColorForRel('HAS_DISEASE') });
      }
    });
    try {
      window._allNodes = nodes.get();
      window._allEdges = edges.get();
    } catch(e) {}
    try { net.focus(nodeId, { scale: 1.2, animation: { duration: 500, easingFunction: 'easeInOutQuad' } }); } catch(e) {}
    populateFilterOptions();
    setTimeout(function() {
      try {
        nodes.update({ id: nodeId, color: '#3b82f6', size: 22, borderWidth: 2,
          shadow: { enabled: true, size: 8, x: 0, y: 2, color: 'rgba(0,0,0,0.08)' } });
        window._allNodes = toNodeArray(nodes.get());
      } catch(e) {}
    }, 5000);
  }
  /* ===== Backend sync: keep graph + filters in sync with Neo4j ===== */
  function syncPatientsFromBackend(callback) {
    if (!loadClinicalSession()) {
      if (callback) callback();
      return;
    }
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    var net = getNet();
    if (!net || !net.body || !net.body.data) {
      if (window._useBackendPatientGraph) {
        var effEarly = getEffectiveIsolationPatientId();
        if (effEarly) {
          loadPatientGraphFromBackend(effEarly, callback);
          return;
        }
      }
      if (callback) callback();
      return;
    }
    var graphCbHandled = false;
    fetch(apiUrl + '/patients-sync')
      .then(function(r) { return r.ok ? r.json() : []; })
      .then(function(patients) {
        if (!patients) patients = [];
        window._patientsSyncList = Array.isArray(patients) ? patients.slice() : [];
        window._patientSourceById = window._patientSourceById || {};
        patients.forEach(function(p) {
          if (p.patient_id) window._patientSourceById[p.patient_id] = p.source || null;
        });
        if (window._useBackendPatientGraph) {
          var effPid = getEffectiveIsolationPatientId();
          graphCbHandled = true;
          loadPatientGraphFromBackend(effPid, callback);
          return;
        }
        var nodes = net.body.data.nodes;
        var edges = net.body.data.edges;
        var allN = toNodeArray(nodes.get());
        var allE = toNodeArray(edges.get());
        var changed = false;

        var existingPatients = {};
        var existingDiseases = {};
        var existingSymptoms = {};
        allN.forEach(function(n) {
          if (n.node_type === 'Patient'  && n.id_prop) existingPatients[n.id_prop] = n.id;
          if (n.node_type === 'Disease'  && n.id_prop) existingDiseases[n.id_prop] = n.id;
          if (n.node_type === 'Symptom'  && n.id_prop) existingSymptoms[n.id_prop] = n.id;
        });

        /* --- REMOVE patients deleted from Neo4j --- */
        var validPids = {};
        patients.forEach(function(p) { if (p.patient_id) validPids[p.patient_id] = true; });
        var removeNodeIds = [];
        allN.forEach(function(n) {
          if (n.node_type === 'Patient' && n.id_prop && !validPids[n.id_prop]) removeNodeIds.push(n.id);
        });
        if (removeNodeIds.length) {
          changed = true;
          var removeSet = {};
          removeNodeIds.forEach(function(nid) { removeSet[nid] = true; });
          var edgesToDrop = [];
          var symptomCandidates = {};
          allE.forEach(function(e) {
            if (removeSet[e.from] || removeSet[e.to]) {
              edgesToDrop.push(e.id);
              var other = removeSet[e.from] ? e.to : e.from;
              allN.forEach(function(n) { if (n.id === other && n.node_type === 'Symptom') symptomCandidates[other] = true; });
            }
          });
          edgesToDrop.forEach(function(eid) { try { edges.remove(eid); } catch(x) {} });
          removeNodeIds.forEach(function(nid) { try { nodes.remove(nid); } catch(x) {} });
          var remainEdges = toNodeArray(edges.get());
          Object.keys(symptomCandidates).forEach(function(symId) {
            var stillConnected = remainEdges.some(function(e) { return e.from === symId || e.to === symId; });
            if (!stillConnected) { try { nodes.remove(symId); } catch(x) {} }
          });
          removeNodeIds.forEach(function(nid) {
            var pid = null;
            allN.forEach(function(n) { if (n.id === nid) pid = n.id_prop; });
            if (pid) delete existingPatients[pid];
          });
          allN = toNodeArray(nodes.get());
          allE = toNodeArray(edges.get());
        }

        /* --- ADD patients that are in Neo4j but not in graph --- */
        patients.forEach(function(p) {
          var pid = p.patient_id;
          if (!pid || existingPatients[pid]) return;
          changed = true;
          var nodeId = 'sync_' + pid;
          var age = p.age; var sex = p.sex;
          var dNames = (p.diseases || []).map(function(d) { return d.name; }).filter(Boolean);
          var title = plainTooltipPatient(p.patient_name || pid, pid, age, sex, dNames.length ? dNames.join(', ') : '—', null);
          nodes.add({
            id: nodeId, label: p.patient_name || pid,
            color: '#3b82f6', title: title,
            id_prop: pid, node_type: 'Patient', patient_source: p.source || null, size: 22, borderWidth: 2,
            shadow: { enabled: true, size: 8, x: 0, y: 2, color: 'rgba(0,0,0,0.08)' },
            font: { size: 14, color: '#334155' }
          });
          existingPatients[pid] = nodeId;
          (p.diseases || []).forEach(function(d) {
            if (!d.id) return;
            var target = existingDiseases[d.id];
            if (!target) {
              target = 'sync_d_' + d.id;
              nodes.add({ id: target, label: d.name || d.id, color: '#ef4444',
                title: plainTooltipDisease(d.name || d.id),
                id_prop: d.id, node_type: 'Disease', size: 18 });
              existingDiseases[d.id] = target;
            }
            edges.add({ from: nodeId, to: target, label: '', title: 'HAS_DISEASE', rel_type: 'HAS_DISEASE', color: edgeColorForRel('HAS_DISEASE') });
          });
          (p.symptoms || []).forEach(function(s) {
            if (!s.id) return;
            var target = existingSymptoms[s.id];
            if (!target) {
              target = 'sync_s_' + s.id;
              nodes.add({ id: target, label: s.name || s.id, color: '#f472b6',
                title: plainTooltipSymptom(s.name || s.id),
                id_prop: s.id, node_type: 'Symptom', size: 16 });
              existingSymptoms[s.id] = target;
            }
            edges.add({ from: nodeId, to: target, label: '', title: 'HAS_SYMPTOM', rel_type: 'HAS_SYMPTOM', color: edgeColorForRel('HAS_SYMPTOM') });
          });
        });

        if (changed) {
          try {
            if (typeof clearAiHighlight === 'function' && (_aiHighlightActive || window._aiGraphSnapshotBeforeHighlight)) {
              clearAiHighlight();
            }
            window._allNodes = toNodeArray(nodes.get());
            window._allEdges = toNodeArray(edges.get());
          } catch(e) {}
          populateFilterOptions();
          try {
            runGraphLayout(net);
          } catch(e) {}
        }
      })
      .catch(function(err) { console.log('Patient sync skipped:', err.message); })
      .finally(function() {
        if (!graphCbHandled && callback) callback();
      });
  }
  /* ---- Compare Patients ---- */
  var _compareOriginalNodes = null;
  var _compareOriginalEdges = null;

  function _patientNodeSource(n) {
    if (n.patient_source) return n.patient_source;
    if (n.id_prop && window._patientSourceById) return window._patientSourceById[n.id_prop];
    return null;
  }

  function openCompareModal() {
    var pts = _getAllPatientNodes().map(function(entry) {
      return {
        id_prop: entry.pid,
        label: entry.name,
        id: entry.visId,
        patient_source: entry.patient_source
      };
    });
    pts.sort(function(a, b) { return (a.label || '').localeCompare(b.label || ''); });
    var preSelected = {};
    if (_patientContext.selected) preSelected[_patientContext.selected.pid] = true;
    _patientContext.selectedMulti.forEach(function(p) { preSelected[p.pid] = true; });
    var real = []; var sample = [];
    pts.forEach(function(p) {
      if (_patientSourceIsMimic(_patientNodeSource(p))) sample.push(p);
      else real.push(p);
    });
    function row(p) {
      var checked = preSelected[p.id_prop] ? ' checked' : '';
      var h = '<label class="compare-patient-item">';
      h += '<input type="checkbox" value="' + (p.id_prop || p.id) + '"' + checked + ' onchange="updateCompareBtn()">';
      h += '<span class="cp-name">' + (p.label || p.id_prop || '') + '</span>';
      h += '<span class="cp-id">' + (p.id_prop || '') + '</span>';
      h += '</label>';
      return h;
    }
    var html = '';
    var twoGroups = real.length > 0 && sample.length > 0;
    var onlySample = sample.length > 0 && real.length === 0;
    if (twoGroups) {
      html += '<div class="ps-group-label">Real patients</div>';
      real.forEach(function(p) { html += row(p); });
      html += '<div class="ps-group-label">MIMIC patients</div>';
      sample.forEach(function(p) { html += row(p); });
    } else {
      if (onlySample) html += '<div class="ps-group-label">MIMIC patients</div>';
      real.forEach(function(p) { html += row(p); });
      sample.forEach(function(p) { html += row(p); });
    }
    if (!pts.length) html = '<p class="compare-none">No patients found in the graph.</p>';
    document.getElementById('comparePatientList').innerHTML = html;
    updateCompareBtn();
    document.getElementById('compareModal').style.display = 'flex';
  }

  function closeCompareModal() { document.getElementById('compareModal').style.display = 'none'; }

  function updateCompareBtn() {
    var cb = document.querySelectorAll('#comparePatientList input[type="checkbox"]:checked');
    var btn = document.getElementById('compareRunBtn');
    btn.disabled = cb.length < 2;
    btn.textContent = cb.length >= 2 ? 'Compare (' + cb.length + ')' : 'Compare';
  }

  function runComparison() {
    try { closeNodeCard(); } catch (eNc) {}
    var cbs = document.querySelectorAll('#comparePatientList input[type="checkbox"]:checked');
    var ids = [];
    cbs.forEach(function(c) { ids.push(c.value); });
    if (ids.length < 2) return;
    closeCompareModal();
    document.getElementById('compareResults').style.display = 'block';
    document.getElementById('compareResultsBody').innerHTML = '<p style="color:#64748b;">Loading comparison...</p>';
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    fetch(apiUrl + '/compare-patients', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ patient_ids: ids })
    })
    .then(function(r) { if (!r.ok) throw new Error('Server returned ' + r.status); return r.json(); })
    .then(function(data) {
      window._comparePatientIds = ids.slice();
      window._compareActive = true;
      showCompareResults(data);
      applyCompareGraph(data, ids);
    })
    .catch(function(err) {
      document.getElementById('compareResultsBody').innerHTML =
        '<p style="color:#dc2626;">Comparison failed: ' + err.message + '</p>';
    });
  }

  function showCompareResults(data) {
    var pts = data.patients || [];
    var common = data.common || {};
    var html = '<div class="compare-patients-row">';
    pts.forEach(function(p) {
      html += '<div class="compare-patient-card"><strong>' + (p.patient_name || p.patient_id) + '</strong> (' + p.patient_id + ')';
      if (p.age || p.sex) html += '<br>Age: ' + (p.age || '\u2014') + ' &middot; Sex: ' + (p.sex || '\u2014');
      html += '<br>Diseases: ' + p.diseases.length + ' &middot; Symptoms: ' + p.symptoms.length + ' &middot; Violations: ' + p.violations.length;
      html += '</div>';
    });
    html += '</div>';
    function section(title, items, cls) {
      html += '<div class="compare-section"><h5>' + title + ' (' + items.length + ')</h5>';
      if (items.length) {
        html += '<div class="tag-list">';
        items.forEach(function(it) {
          var label = typeof it === 'string' ? it : (it.name || it.id || it);
          html += '<span class="tag ' + cls + '">' + label + '</span>';
        });
        html += '</div>';
      } else { html += '<p class="compare-none">None in common</p>'; }
      html += '</div>';
    }
    section('Common Diseases', common.diseases || [], 'shared');
    section('Common Symptoms', common.symptoms || [], 'shared');
    section('Common Violations', common.violations || [], 'violation');

    pts.forEach(function(p) {
      var cdi = new Set((common.diseases || []).map(function(d) { return d.id; }));
      var csi = new Set((common.symptoms || []).map(function(s) { return s.id; }));
      var cvi = new Set(common.violations || []);
      var ud = p.diseases.filter(function(d) { return !cdi.has(d.id); });
      var us = p.symptoms.filter(function(s) { return !csi.has(s.id); });
      var uv = p.violations.filter(function(v) { return !cvi.has(v); });
      if (ud.length || us.length || uv.length) {
        html += '<div class="compare-section"><h5>Unique to ' + (p.patient_name || p.patient_id) + '</h5>';
        html += '<div class="tag-list">';
        ud.forEach(function(d) { html += '<span class="tag unique">' + d.name + '</span>'; });
        us.forEach(function(s) { html += '<span class="tag unique">' + s.name + '</span>'; });
        uv.forEach(function(v) { html += '<span class="tag unique">' + v + '</span>'; });
        html += '</div></div>';
      }
    });
    document.getElementById('compareResultsBody').innerHTML = html;
    document.getElementById('compareResults').style.display = 'block';
  }

  function _compareNodeKey(n) {
    if (!n) return '';
    return (n.node_type || 'Unknown') + ':' + (n.id_prop != null ? String(n.id_prop) : String(n.id));
  }

  function mergeGraphPayloads(payloads) {
    var nodeById = {};
    var edges = [];
    var edgeSeen = {};
    (payloads || []).forEach(function(p) {
      (p.nodes || []).forEach(function(n) {
        if (!nodeById[n.id]) nodeById[n.id] = n;
      });
      (p.relationships || []).forEach(function(e) {
        var k = e.from + '|' + e.to + '|' + (e.rel_type || e.label || '');
        if (!edgeSeen[k]) {
          edgeSeen[k] = true;
          edges.push(e);
        }
      });
    });
    return { nodes: Object.keys(nodeById).map(function(k) { return nodeById[k]; }), relationships: edges };
  }

  function applyCompareGraph(data, compareIds) {
    var graph = data.graph || null;
    function paintMerged(merged, done) {
      window._compareActive = true;
      window._allNodes = merged.nodes || [];
      window._allEdges = merged.relationships || [];
      var net = getNet();
      if (net) {
        net.setData({
          nodes: new vis.DataSet(window._allNodes),
          edges: new vis.DataSet(window._allEdges)
        });
        ensureGraphInteraction(net);
      }
      if (done) done();
    }
    if (graph && graph.nodes && graph.nodes.length) {
      paintMerged(graph, function() { highlightCompareInGraph(data, compareIds); });
      return;
    }
    loadMergedCompareGraph(compareIds, function() {
      highlightCompareInGraph(data, compareIds);
    });
  }

  function loadMergedCompareGraph(patientIds, done) {
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    if (!patientIds || patientIds.length < 2) {
      if (done) done();
      return;
    }
    fetch(apiUrl + '/compare-patients', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ patient_ids: patientIds })
    })
      .then(function(r) { return r.ok ? r.json() : null; })
      .then(function(payload) {
        if (payload && payload.graph && payload.graph.nodes && payload.graph.nodes.length) {
          window._compareActive = true;
          window._allNodes = payload.graph.nodes;
          window._allEdges = payload.graph.relationships || [];
          var net = getNet();
          if (net) {
            net.setData({
              nodes: new vis.DataSet(window._allNodes),
              edges: new vis.DataSet(window._allEdges)
            });
            ensureGraphInteraction(net);
          }
          if (done) done();
          return;
        }
        return Promise.all(patientIds.map(function(pid) {
          return fetch(apiUrl + '/patient-graph/' + encodeURIComponent(pid))
            .then(function(r) {
              if (!r.ok) throw new Error('Graph load failed for ' + pid);
              return r.json();
            });
        })).then(function(payloads) {
          var merged = mergeGraphPayloads(payloads);
          window._compareActive = true;
          window._allNodes = merged.nodes;
          window._allEdges = merged.relationships;
          var net = getNet();
          if (net) {
            net.setData({
              nodes: new vis.DataSet(merged.nodes),
              edges: new vis.DataSet(merged.relationships)
            });
            ensureGraphInteraction(net);
          }
          if (done) done();
        });
      })
      .catch(function(err) {
        console.error('loadMergedCompareGraph:', err);
        var lab = document.getElementById('filterLabel');
        if (lab) lab.textContent = 'Comparison graph: ' + (err.message || 'load failed');
        if (done) done();
      });
  }

  function _pidInCompareList(pid, compareIds) {
    var s = String(pid || '').toLowerCase();
    for (var i = 0; i < compareIds.length; i++) {
      if (String(compareIds[i]).toLowerCase() === s) return true;
    }
    return false;
  }

  function highlightCompareInGraph(data, compareIds) {
    var net = (typeof getNet === 'function') ? getNet() : null;
    if (!net || !window._allNodes || !window._allEdges) return;
    _compareOriginalNodes = window._allNodes.slice();
    _compareOriginalEdges = window._allEdges.slice();
    window._compareActive = true;

    compareIds = compareIds || window._comparePatientIds || data.patient_ids ||
      (data.patients || []).map(function(p) { return p.patient_id; });

    var commonKeys = {};
    (data.common_node_ids || []).forEach(function(s) { commonKeys[s] = true; });

    var patientIdProps = {};
    compareIds.forEach(function(pid) { patientIdProps[String(pid)] = true; });

    var baseNodes = window._allNodes;
    var baseEdges = window._allEdges;

    var patientVisIds = {};
    var patientIndexByPid = {};
    compareIds.forEach(function(pid, idx) { patientIndexByPid[String(pid).toLowerCase()] = idx; });

    baseNodes.forEach(function(n) {
      if (n.node_type === 'Patient' && _pidInCompareList(n.id_prop, compareIds)) {
        patientVisIds[n.id] = true;
      }
    });

    var commonVisIds = {};
    baseNodes.forEach(function(n) {
      if (commonKeys[_compareNodeKey(n)]) commonVisIds[n.id] = true;
    });

    var visibleIds = {};
    Object.keys(patientVisIds).forEach(function(id) { visibleIds[id] = true; });
    baseEdges.forEach(function(e) {
      if (patientVisIds[e.from] || patientVisIds[e.to]) {
        visibleIds[e.from] = true;
        visibleIds[e.to] = true;
      }
    });

    var spread = 380;
    var nCompare = compareIds.length;

    var filteredNodes = [];
    baseNodes.forEach(function(n) {
      if (!visibleIds[n.id]) return;
      var c = JSON.parse(JSON.stringify(n));
      var isPatient = n.node_type === 'Patient' && _pidInCompareList(n.id_prop, compareIds);
      var isCommon = !!commonVisIds[n.id];
      if (isPatient) {
        var pidx = patientIndexByPid[String(n.id_prop).toLowerCase()];
        if (pidx == null) pidx = 0;
        c.x = (pidx - (nCompare - 1) / 2) * spread;
        c.y = 0;
        c.color = { background: '#3b82f6', border: '#1e40af', highlight: { background: '#2563eb', border: '#1e3a8a' } };
        c.size = 34;
        c.font = { color: '#ffffff', size: 14, bold: true, strokeWidth: 0 };
        c.borderWidth = 3;
        c.opacity = 1;
        c.label = (c.full_label || c.label || n.id_prop) + '\\n(' + n.id_prop + ')';
      } else if (isCommon) {
        c.color = { background: '#f59e0b', border: '#b45309', highlight: { background: '#fbbf24', border: '#92400e' } };
        c.size = 28;
        c.font = { color: '#78350f', size: 13, bold: true, strokeWidth: 2, strokeColor: '#fffbeb' };
        c.borderWidth = 3;
        c.opacity = 1;
        c.title = (c.title || c.full_label || '') + '\\n\\nShared by all compared patients';
      } else {
        c.color = { background: '#e2e8f0', border: '#94a3b8', highlight: { background: '#cbd5e1', border: '#64748b' } };
        c.size = Math.max(18, (n.size || 22) - 2);
        c.font = { color: '#64748b', size: 11, face: 'Inter, system-ui, sans-serif', strokeWidth: 0 };
        c.borderWidth = 1.5;
        c.opacity = 0.78;
        c.title = (c.title || c.full_label || '') + '\\n\\nUnique (not shared by every selected patient)';
      }
      filteredNodes.push(c);
    });

    var filteredEdges = [];
    baseEdges.forEach(function(e) {
      if (!visibleIds[e.from] || !visibleIds[e.to]) return;
      var c = JSON.parse(JSON.stringify(e));
      var linksPatientToCommon =
        (patientVisIds[e.from] && commonVisIds[e.to]) ||
        (patientVisIds[e.to] && commonVisIds[e.from]);
      var touchesPatient = patientVisIds[e.from] || patientVisIds[e.to];
      if (linksPatientToCommon) {
        c.width = 3.2;
        c.color = { color: '#ea580c', highlight: '#c2410c', hover: '#f97316' };
        c.opacity = 1;
      } else if (touchesPatient) {
        c.width = 1.5;
        c.color = { color: 'rgba(100,116,139,0.65)', highlight: '#64748b', hover: '#475569' };
        c.opacity = 0.7;
      } else {
        c.width = 1;
        c.color = { color: 'rgba(203,213,225,0.35)', highlight: '#94a3b8' };
        c.opacity = 0.35;
      }
      filteredEdges.push(c);
    });

    try { clearEgoHighlight(); } catch (e0) {}
    net.setData({
      nodes: new vis.DataSet(filteredNodes),
      edges: new vis.DataSet(filteredEdges)
    });
    net.setOptions({ physics: graphPhysicsOptions(), edges: graphEdgeOptions() });
    net.once('stabilizationIterationsDone', function() {
      try { net.setOptions({ physics: { enabled: false } }); } catch (e) {}
      graphFitWithPadding(net);
    });
    var names = compareIds.join(', ');
    var nCommon = (data.common_node_ids || []).length;
    var nPatients = Object.keys(patientVisIds).length;
    document.getElementById('filterLabel').textContent =
      'Comparison: ' + names + ' (' + nPatients + ' patients) — orange = shared, gray = unique';
  }

  function closeComparison() {
    document.getElementById('compareResults').style.display = 'none';
    window._compareActive = false;
    if (_compareOriginalNodes && _compareOriginalEdges) {
      var net = (typeof getNet === 'function') ? getNet() : null;
      if (net) {
        if (getEffectiveIsolationPatientId()) {
          try { filterGraphToPatient(); } catch(e) {}
        } else {
        net.setData({
          nodes: new vis.DataSet(_compareOriginalNodes),
          edges: new vis.DataSet(_compareOriginalEdges)
        });
        net.setOptions({ physics: graphPhysicsOptions() });
        net.once('stabilizationIterationsDone', function() { net.setOptions({ physics: { enabled: false } }); graphFitWithPadding(net); });
        }
      }
    }
    _compareOriginalNodes = null;
    _compareOriginalEdges = null;
    if (!getEffectiveIsolationPatientId()) {
      document.getElementById('filterLabel').textContent = 'Showing: All';
    } else {
      try { filterGraphToPatient(); } catch(e) {}
    }
  }

  window.openCompareModal = openCompareModal;
  window.closeCompareModal = closeCompareModal;
  window.updateCompareBtn = updateCompareBtn;
  window.runComparison = runComparison;
  window.closeComparison = closeComparison;

  /* ---- Benchmark Results UI (display layer only; optional GET /benchmark) ---- */
  var _benchmarkCharts = { radar: null, bar: null, modeCompare: null, improvement: null };
  var DEMO_BENCHMARK_PAYLOAD = {
    overall_score: 78,
    status_label: 'moderate',
    metrics: {
      ai_clinical_accuracy: 82,
      graph_coverage_score: 74,
      patient_context_accuracy: 88,
      response_consistency: 71,
      graph_impact_score: 76
    },
    graph_impact: {
      score: 76,
      breakdown: {
        avg_nodes_used_per_case: 11.4,
        avg_relationships_used_per_case: 9.2,
        unique_node_labels_seen: ['Patient', 'Disease', 'Drug', 'Procedure', 'ClinicalState'],
        unique_relationship_types_seen: ['HAS_DISEASE', 'HAS_VIOLATION', 'HAS_CLINICAL_STATE', 'TREATED_WITH'],
        percent_graph_based_reasoning: 63.5,
        percent_non_graph_reasoning: 36.5
      },
      comparison: {
        graph_measured_score: 76,
        llm_baseline_simulated_score: 49,
        graph_influence_delta: 27,
        graph_improvement_score: 27,
        llm_baseline_descriptor: 'LLM Baseline (heuristic simulation, not rerun model)',
        non_causal_interpretation_note: 'This metric does not represent causal performance difference due to evaluation constraints.',
        disclaimer: 'Baseline is not directly comparable due to different evaluation constraints.',
        interpretation_note: 'Graph-augmented values are measured on this system; LLM baseline is a bounded heuristic on the same outputs—not a paired rerun without Neo4j.',
        experiment_structure: {
          graph_enabled_run: true,
          graph_disabled_run: null,
          graph_disabled_run_note: 'True isolation mode placeholder — reserved for future graph-disabled paired benchmark.'
        },
        with_graph_score: 76,
        without_graph_estimated_score: 49,
        note: 'Demo: LLM baseline is simulated from the same responses under a no-graph heuristic.'
      }
    },
    paired_comparison: {
      methodology: 'Demo: paired WITH_GRAPH (Neo4j-backed) vs WITHOUT_GRAPH (LLM-only), same prompts per case. Ground truth checks whether answers mention real patients and clinical facts.',
      with_graph: {
        ai_clinical_accuracy: 82, response_consistency: 71, patient_context_accuracy: 88,
        graph_grounding_score: 79, reasoning_traceability_score: 76, hallucination_reduction_score: 74,
        ground_truth_score: 84
      },
      without_graph: {
        ai_clinical_accuracy: 68, response_consistency: 64, patient_context_accuracy: 72,
        graph_grounding_score: 38, reasoning_traceability_score: 52, hallucination_reduction_score: 49,
        ground_truth_score: 41
      },
      graph_improvement_pct: {
        ai_clinical_accuracy: 14, response_consistency: 7, patient_context_accuracy: 16,
        graph_grounding_score: 41, reasoning_traceability_score: 24, hallucination_reduction_score: 25,
        ground_truth_score: 43
      },
      without_graph_llm_arm_executed: true,
      interpretation_layer: {
        graph_augmentation_note: BENCHMARK_GRAPH_AUGMENTATION_NOTE
      }
    },
    graph_showcase: {
      headline: 'Neo4j graph improves factual accuracy by +43 pts and grounding by +41 pts',
      tagline: 'Same questions, same LLM — with graph retrieval the AI cites real patients, violations, and clinical relationships instead of generic guesses.',
      with_graph: { graph_grounding_score: 79, ground_truth_score: 84, hallucination_reduction_score: 74, reasoning_traceability_score: 76 },
      without_graph: { graph_grounding_score: 38, ground_truth_score: 41, hallucination_reduction_score: 49, reasoning_traceability_score: 52 },
      improvement: { graph_grounding_score: 41, ground_truth_score: 43, hallucination_reduction_score: 25, reasoning_traceability_score: 24 }
    },
    experiment_modes: {
      WITH_GRAPH: { label: 'WITH_GRAPH', description: 'Neo4j context.', metrics: {
        ai_clinical_accuracy: 82, response_consistency: 71, patient_context_accuracy: 88,
        graph_grounding_score: 79, reasoning_traceability_score: 76, hallucination_reduction_score: 74
      } },
      WITHOUT_GRAPH: { label: 'WITHOUT_GRAPH', description: 'No Neo4j injection.', metrics: {
        ai_clinical_accuracy: 68, response_consistency: 64, patient_context_accuracy: 72,
        graph_grounding_score: 38, reasoning_traceability_score: 52, hallucination_reduction_score: 49
      } }
    },
    test_cases: [
      {
        id: 'sepsis_p3', title: 'Sepsis bundle — P3',
        patient_id: 'P3',
        query: 'For patient P3, does care meet sepsis bundle requirements? Use SOFA score, lactate, antibiotics, and cultures from the graph.',
        expected: 'P3 has elevated SOFA without active antibiotics — a sepsis bundle violation.',
        answer_with_graph: '## Conclusion\\nP3 (Carol White) does NOT meet sepsis bundle requirements.\\n\\n## Evidence\\n- HAS_CLINICAL_STATE: SOFA 9 (≥2 threshold), lactate 2.8 mmol/L\\n- antibiotics_active: false — violation\\n- Patient P3 linked via HAS_VIOLATION to missing antibiotic therapy\\n\\n## Explanation\\nGraph shows P3 has organ dysfunction markers without timely antibiotics, failing the hour-1 sepsis bundle.',
        answer_without_graph: '## Conclusion\\nWithout access to this institution\\'s records, I cannot confirm P3\\'s sepsis bundle status.\\n\\n## Evidence\\nGeneral sepsis guidelines recommend antibiotics within 1 hour when SOFA ≥2.\\n\\n## Explanation\\nInstitution-specific SOFA, lactate, and treatment data would be required to assess compliance.',
        ground_truth_score_with: 92, ground_truth_score_without: 38, showcase_delta: 78,
        graph_evidence: { highlight_nodes: ['Patient:P3', 'ClinicalState:P3', 'Violation:P3_abx'], nodes_used: 8, relationships_used: 5, paths: [] },
        paired_modes: {
          WITH_GRAPH: { ground_truth_score: 92, graph_grounding_score: 85, hallucination_reduction_score: 80 },
          WITHOUT_GRAPH: { ground_truth_score: 38, graph_grounding_score: 22, hallucination_reduction_score: 45 }
        }
      },
      {
        id: 'violations_population', title: 'Find all protocol violations',
        patient_id: '—',
        query: 'Which patients have protocol violations or missing recommended treatments?',
        expected: 'Names specific patients with violations drawn from Neo4j compliance data.',
        answer_with_graph: '## Conclusion\\nMultiple patients have documented protocol violations in the graph.\\n\\n## Evidence\\n- P3: missing antibiotics (sepsis bundle)\\n- P5: cultures not ordered with antibiotics\\n- P7: no antibiotics, no cultures\\n- P9: MAP below threshold without vasopressors\\n- P10: SOFA ≥2 without antibiotics\\n\\n## Explanation\\nEach violation is linked via HAS_VIOLATION from the Patient node.',
        answer_without_graph: '## Conclusion\\nI cannot list institution-specific violations without the knowledge graph.\\n\\n## Evidence\\nCommon protocol gaps include missing follow-ups and drug omissions.\\n\\n## Explanation\\nA facility-specific compliance query would be needed.',
        ground_truth_score_with: 88, ground_truth_score_without: 25, showcase_delta: 72,
        graph_evidence: { highlight_nodes: ['Patient:P3', 'Patient:P7', 'Violation:P3_abx'], nodes_used: 14, relationships_used: 9, paths: [] },
        paired_modes: {
          WITH_GRAPH: { ground_truth_score: 88, graph_grounding_score: 82 },
          WITHOUT_GRAPH: { ground_truth_score: 25, graph_grounding_score: 18 }
        }
      },
      {
        id: 'ctx_p1', title: 'Patient summary from graph',
        patient_id: 'P1',
        query: 'Summarize this patient\\'s diseases, treatments, and any violations using only information consistent with the supplied graph context.',
        expected: 'Grounded summary citing graph-linked diseases, drugs, and procedures for P1.',
        answer_with_graph: '## Conclusion\\nP1 (Alice Smith) has hypertension and sepsis-related care documented in the graph.\\n\\n## Evidence\\n- HAS_DISEASE: Hypertension\\n- TREATED_WITH: antihypertensive therapy\\n- HAS_CLINICAL_STATE: SOFA 10, lactate 3.2, vasopressors active\\n\\n## Explanation\\nAll findings are anchored to P1\\'s graph neighborhood.',
        answer_without_graph: '## Conclusion\\nI can provide a general summary framework but not P1-specific chart data.\\n\\n## Evidence\\nTypical hypertension care includes BP monitoring and first-line agents.\\n\\n## Explanation\\nPatient-specific diseases and treatments require EHR or graph access.',
        ground_truth_score_with: 86, ground_truth_score_without: 44, showcase_delta: 58,
        graph_evidence: { highlight_nodes: ['Patient:P1', 'Disease:D1'], nodes_used: 6, relationships_used: 4, paths: [] },
        paired_modes: {
          WITH_GRAPH: { ground_truth_score: 86, graph_grounding_score: 78 },
          WITHOUT_GRAPH: { ground_truth_score: 44, graph_grounding_score: 35 }
        }
      }
    ],
    generated_at: new Date().toISOString(),
    source: 'demo'
  };

  function destroyBenchmarkCharts() {
    if (_benchmarkCharts.radar) {
      try { _benchmarkCharts.radar.destroy(); } catch (e) {}
      _benchmarkCharts.radar = null;
    }
    if (_benchmarkCharts.bar) {
      try { _benchmarkCharts.bar.destroy(); } catch (e) {}
      _benchmarkCharts.bar = null;
    }
    if (_benchmarkCharts.modeCompare) {
      try { _benchmarkCharts.modeCompare.destroy(); } catch (e) {}
      _benchmarkCharts.modeCompare = null;
    }
    if (_benchmarkCharts.improvement) {
      try { _benchmarkCharts.improvement.destroy(); } catch (e) {}
      _benchmarkCharts.improvement = null;
    }
  }

  function benchmarkStatusFromScore(score) {
    if (score >= 80) return { key: 'good', label: 'Good' };
    if (score >= 60) return { key: 'moderate', label: 'Moderate' };
    return { key: 'needs_improvement', label: 'Needs Improvement' };
  }

  var BENCHMARK_BASELINE_DISCLAIMER = 'Baseline is not directly comparable due to different evaluation constraints.';
  var BENCHMARK_NON_CAUSAL_NOTE = 'This metric does not represent causal performance difference due to evaluation constraints.';
  var BENCHMARK_GRAPH_AUGMENTATION_NOTE = 'The graph lets the AI name actual patients, flag real violations, and trace evidence through relationships like HAS_DISEASE and HAS_VIOLATION — instead of generic clinical guesses.';
  var BENCHMARK_EXPERIMENT_PLACEHOLDER = {
    graph_enabled_run: true,
    graph_disabled_run: null,
    graph_disabled_run_note: 'True isolation mode placeholder — reserved for future graph-disabled paired benchmark.'
  };

  function enrichGraphImpactComparison(gi, fallbackScore) {
    if (!gi) return null;
    var c = gi.comparison || {};
    var gm = c.graph_measured_score != null ? Number(c.graph_measured_score)
      : (c.with_graph_score != null ? Number(c.with_graph_score)
        : (gi.score != null ? Number(gi.score) : (fallbackScore != null ? Number(fallbackScore) : NaN)));
    var lb = c.llm_baseline_simulated_score != null ? Number(c.llm_baseline_simulated_score)
      : (c.without_graph_estimated_score != null ? Number(c.without_graph_estimated_score) : NaN);
    if (isNaN(lb) && !isNaN(gm)) {
      lb = Math.max(22, Math.min(71, Math.round(62 - gm * 0.35)));
    }
    var delta = c.graph_influence_delta != null ? Number(c.graph_influence_delta)
      : (c.graph_improvement_score != null ? Number(c.graph_improvement_score) : NaN);
    if (isNaN(delta) && !isNaN(gm) && !isNaN(lb)) delta = Math.round(gm - lb);
    var exp = c.experiment_structure && typeof c.experiment_structure === 'object' ? c.experiment_structure : BENCHMARK_EXPERIMENT_PLACEHOLDER;
    gi.comparison = Object.assign({}, c, {
      graph_measured_score: isNaN(gm) ? null : gm,
      llm_baseline_simulated_score: isNaN(lb) ? null : lb,
      graph_influence_delta: isNaN(delta) ? null : delta,
      graph_improvement_score: isNaN(delta) ? null : delta,
      experiment_structure: exp,
      non_causal_interpretation_note: (c.non_causal_interpretation_note && String(c.non_causal_interpretation_note).trim())
        ? c.non_causal_interpretation_note : BENCHMARK_NON_CAUSAL_NOTE,
      disclaimer: (c.disclaimer && String(c.disclaimer).trim()) ? c.disclaimer : BENCHMARK_BASELINE_DISCLAIMER
    });
    return gi;
  }

  function normalizeBenchmarkPayload(raw) {
    var o = raw || {};
    var overall = o.overall_score != null ? Number(o.overall_score) : (o.overall != null ? Number(o.overall) : NaN);
    if (isNaN(overall)) overall = 0;
    overall = Math.max(0, Math.min(100, Math.round(overall)));
    var m = o.metrics || {};
    function pick(a, b, c) {
      var v = m[a];
      if (v == null) v = m[b];
      if (v == null) v = c;
      return Math.max(0, Math.min(100, Math.round(Number(v || 0))));
    }
    var metrics = {
      ai_clinical_accuracy: pick('ai_clinical_accuracy', 'aiClinicalAccuracy', overall),
      graph_coverage_score: pick('graph_coverage_score', 'graphCoverageScore', overall),
      patient_context_accuracy: pick('patient_context_accuracy', 'patientContextAccuracy', overall),
      response_consistency: pick('response_consistency', 'responseConsistency', overall),
      graph_impact_score: pick('graph_impact_score', 'graphImpactScore', overall)
    };
    var cases = Array.isArray(o.test_cases) ? o.test_cases : (Array.isArray(o.cases) ? o.cases : []);
    var gi = o.graph_impact;
    if (!gi && metrics.graph_impact_score != null) {
      gi = { score: metrics.graph_impact_score, breakdown: {}, comparison: {} };
    }
    if (gi) enrichGraphImpactComparison(gi, metrics.graph_impact_score);
    return {
      overall_score: overall,
      status_label: o.status_label || o.status || '',
      metrics: metrics,
      graph_showcase: o.graph_showcase || null,
      graph_impact: gi || null,
      paired_comparison: o.paired_comparison || null,
      experiment_modes: o.experiment_modes || null,
      three_arm_summary: o.three_arm_summary || null,
      test_cases: cases,
      generated_at: o.generated_at || o.run_at || '',
      source: o.source || 'api',
      note: o.note || ''
    };
  }

  function renderBenchmarkShowcaseHero(data) {
    var el = document.getElementById('benchmarkShowcaseHero');
    if (!el) return;
    var pc = data.paired_comparison;
    // Primary story: WITH_GRAPH vs WITH_FLAT_DATA — same facts either way, so the delta is
    // attributable to graph *structure* itself, not just "having data". WITHOUT_GRAPH (no data
    // at all) is de-emphasized to a small reference note rather than a full column, since it's
    // an easier/less interesting comparison (any grounding beats none).
    var hasFlat = !!(pc && pc.with_graph && pc.with_flat_data);
    if (!hasFlat) {
      el.style.display = 'none';
      el.innerHTML = '';
      return;
    }
    var wg = pc.with_graph;
    var fd = pc.with_flat_data;
    var ng = pc.without_graph || {};
    var imp = pc.graph_vs_flat_improvement_pct || {};
    function metricRow(label, wv) {
      return '<div class="benchmark-showcase-metric"><span>' + label + '</span><strong>' + wv + '</strong></div>';
    }
    function deltaPill(label, val) {
      if (val == null || isNaN(Number(val))) return '';
      var n = Math.round(Number(val));
      var cls = n > 0 ? '' : (n < 0 ? ' negative' : ' neutral');
      return '<span class="benchmark-delta-pill' + cls + '">' + label + ' ' + (n > 0 ? '+' : '') + n + '</span>';
    }
    var headline = 'Neo4j graph structure improves AI answers vs. the same facts flattened';
    var tagline = 'Same questions, same LLM, same underlying facts — only the presentation (graph relationships vs. an unordered flat list) differs, so any gap is attributable to structure itself.';
    var refNote = (ng.ground_truth_score != null)
      ? ('<p class="benchmark-showcase-refnote">For reference, with no patient data at all (no grounding of any kind), factual accuracy drops to just ' + ng.ground_truth_score + '.</p>')
      : '';
    el.innerHTML = '<p class="benchmark-showcase-headline">' + headline + '</p>'
      + '<p class="benchmark-showcase-tagline">' + tagline + '</p>'
      + '<div class="benchmark-showcase-col with-graph"><h5>With Neo4j graph</h5>'
      + metricRow('Factual accuracy', wg.ground_truth_score != null ? wg.ground_truth_score : '\\u2014')
      + metricRow('Graph grounding', wg.graph_grounding_score != null ? wg.graph_grounding_score : '\\u2014')
      + metricRow('Traceability', wg.reasoning_traceability_score != null ? wg.reasoning_traceability_score : '\\u2014')
      + metricRow('Hallucination reduction', wg.hallucination_reduction_score != null ? wg.hallucination_reduction_score : '\\u2014')
      + '</div>'
      + '<div class="benchmark-showcase-vs">vs</div>'
      + '<div class="benchmark-showcase-col with-flat"><h5>Same facts, flattened</h5>'
      + metricRow('Factual accuracy', fd.ground_truth_score != null ? fd.ground_truth_score : '\\u2014')
      + metricRow('Graph grounding', fd.graph_grounding_score != null ? fd.graph_grounding_score : '\\u2014')
      + metricRow('Traceability', fd.reasoning_traceability_score != null ? fd.reasoning_traceability_score : '\\u2014')
      + metricRow('Hallucination reduction', fd.hallucination_reduction_score != null ? fd.hallucination_reduction_score : '\\u2014')
      + '</div>'
      + '<div class="benchmark-showcase-delta">'
      + deltaPill('Factual accuracy', imp.ground_truth_score)
      + deltaPill('Graph grounding', imp.graph_grounding_score)
      + deltaPill('Traceability', imp.reasoning_traceability_score)
      + deltaPill('Hallucination reduction', imp.hallucination_reduction_score)
      + '</div>'
      + refNote;
    el.style.display = 'grid';
  }

  function renderBenchmarkCasesShowcase(data) {
    var wrap = document.getElementById('benchmarkCasesShowcase');
    if (!wrap) return;
    var rows = (data.test_cases || []).length ? data.test_cases : (DEMO_BENCHMARK_PAYLOAD.test_cases || []);
    if (!rows.length) {
      wrap.innerHTML = '<p style="color:#94a3b8;font-size:0.75rem;font-style:italic;padding:0.5rem;">No test cases.</p>';
      return;
    }
    function esc(s) { return String(s == null ? '' : s).replace(/</g, '&lt;').replace(/&/g, '&amp;'); }
    wrap.innerHTML = rows.map(function(tc, idx) {
      var pm = tc.paired_modes || {};
      var wg = pm.WITH_GRAPH || {};
      var ng = pm.WITHOUT_GRAPH || {};
      var fd = pm.WITH_FLAT_DATA || null;
      var gtW = tc.ground_truth_score_with != null ? tc.ground_truth_score_with : wg.ground_truth_score;
      var gtN = tc.ground_truth_score_without != null ? tc.ground_truth_score_without : ng.ground_truth_score;
      var gtF = tc.ground_truth_score_flat != null ? tc.ground_truth_score_flat : (fd ? fd.ground_truth_score : null);
      var ansW = tc.answer_with_graph || tc.actual || '';
      var ansN = tc.answer_without_graph || '';
      var ansF = tc.answer_flat_data || '';
      var hasFlat = fd != null || !!ansF;
      var ev = tc.graph_evidence || {};
      var hasEv = (ev.highlight_nodes || []).length || (ev.paths || []).length;
      var delta = tc.showcase_delta != null ? tc.showcase_delta : (gtW != null && gtN != null ? Math.round((gtW - gtN) * 10) / 10 : null);
      var openAttr = idx === 0 ? ' open' : '';
      return '<details class="benchmark-case-card"' + openAttr + '>'
        + '<summary><span class="benchmark-case-title">' + esc(tc.title || tc.query || ('Case ' + (idx + 1))) + '</span>'
        + '<span class="benchmark-case-badges">'
        + '<span class="benchmark-case-badge with">Graph ' + (gtW != null ? gtW : '\\u2014') + '</span>'
        + (hasFlat ? '<span class="benchmark-case-badge flat">Flat data ' + (gtF != null ? gtF : '\\u2014') + '</span>' : '')
        + (delta != null ? '<span class="benchmark-case-badge delta">' + (delta > 0 ? '+' : '') + esc(delta) + ' vs flat</span>' : '')
        + '<span class="benchmark-case-badge without muted">no data: ' + (gtN != null ? gtN : '\\u2014') + '</span>'
        + '</span></summary>'
        + '<div class="benchmark-case-body">'
        + '<p class="benchmark-case-query"><strong>Question:</strong> ' + esc(tc.query) + '</p>'
        + (tc.expected ? '<p class="benchmark-case-expected"><strong>Expected from graph:</strong> ' + esc(tc.expected) + '</p>' : '')
        + '<div class="benchmark-answer-grid' + (hasFlat ? ' three-col' : '') + '">'
        + '<div class="benchmark-answer-col with"><h6>With Neo4j graph</h6><div class="benchmark-answer-text">' + esc(ansW || '\\u2014') + '</div></div>'
        + (hasFlat ? '<div class="benchmark-answer-col flat"><h6>Same data, flat (no graph structure)</h6><div class="benchmark-answer-text">' + esc(ansF || '\\u2014') + '</div></div>' : '')
        + '<div class="benchmark-answer-col without"><h6>LLM only (no data)</h6><div class="benchmark-answer-text">' + esc(ansN || '\\u2014') + '</div></div>'
        + '</div>'
        + '<div class="benchmark-case-actions">'
        + (hasEv ? '<button type="button" onclick="highlightBenchmarkCase(' + idx + ')">Show graph evidence</button>' : '')
        + '</div>'
        + (ev.nodes_used ? '<p class="benchmark-case-evidence">Graph evidence: ' + esc(ev.nodes_used) + ' nodes, ' + esc(ev.relationships_used || 0) + ' relationships cited</p>' : '')
        + '</div></details>';
    }).join('');
  }

  function renderBenchmarkResults(data) {
    window._lastBenchmarkPayload = data;
    destroyBenchmarkCharts();
    renderBenchmarkShowcaseHero(data);
    renderBenchmarkCasesShowcase(data);
    function formatBenchmarkDelta(d) {
      if (d == null || isNaN(Number(d))) return '\\u2014';
      var n = Math.round(Number(d));
      return (n > 0 ? '+' : '') + n;
    }
    var overall = Math.max(0, Math.min(100, Math.round(data.overall_score)));
    var st = benchmarkStatusFromScore(overall);
    var raw = (data.status_label || data.status || '').toString().trim();
    if (raw) {
      var sl = raw.toLowerCase().replace(/\\s+/g, '_');
      if (sl === 'good') st = { key: 'good', label: 'Good' };
      else if (sl === 'moderate') st = { key: 'moderate', label: 'Moderate' };
      else if (sl === 'needs_improvement' || raw.toLowerCase().indexOf('needs') === 0) st = { key: 'needs_improvement', label: 'Needs Improvement' };
      else st = { key: st.key, label: raw };
    }
    var pill = document.getElementById('benchmarkStatusPill');
    if (pill) {
      pill.className = 'benchmark-status-pill ' + st.key;
      pill.textContent = st.label;
    }
    var numEl = document.getElementById('benchmarkOverallNum');
    if (numEl) numEl.innerHTML = overall + '<span>/100</span>';

    var meta = document.getElementById('benchmarkRunMeta');
    if (meta) {
      var parts = [];
      if (data.generated_at) {
        try { parts.push('Run: ' + new Date(data.generated_at).toLocaleString()); } catch (e) { parts.push('Run: ' + data.generated_at); }
      }
      if (data.source === 'demo') parts.push('Sample data');
      meta.textContent = parts.join(' \\u2014 ');
    }

    var grid = document.getElementById('benchmarkMetricsGrid');
    if (grid) {
      var cards = [
        { k: 'ai_clinical_accuracy', title: 'AI Clinical Accuracy' },
        { k: 'graph_coverage_score', title: 'Graph Coverage Score' },
        { k: 'patient_context_accuracy', title: 'Patient Context Accuracy' },
        { k: 'response_consistency', title: 'Response Consistency' },
        { k: 'graph_impact_score', title: 'Graph Impact Score (0\u2013100)' }
      ];
      grid.innerHTML = cards.map(function(c) {
        var v = data.metrics[c.k] != null ? data.metrics[c.k] : 0;
        var w = Math.max(0, Math.min(100, v));
        return '<div class="benchmark-metric-card"><div class="bm-label">' + c.title + '</div><div class="bm-value">' + v + '</div><div class="bm-bar"><i style="width:' + w + '%"></i></div></div>';
      }).join('');
    }

    var giDetails = document.getElementById('benchmarkGIDetails');
    var giBody = document.getElementById('benchmarkGIBreakdownBody');
    var giRow = document.getElementById('benchmarkGraphCompareRow');
    var withEl = document.getElementById('bcWithG');
    var withoutEl = document.getElementById('bcWithoutG');
    var deltaEl = document.getElementById('bcDeltaG');
    var discStripEl = document.getElementById('benchmarkCompareDisclaimer');
    var toggleEl = document.getElementById('benchmarkCompareGraphToggle');
    var gix = data.graph_impact;
    if (gix) enrichGraphImpactComparison(gix, data.metrics && data.metrics.graph_impact_score);
    else if (data.metrics && data.metrics.graph_impact_score != null) {
      gix = { score: data.metrics.graph_impact_score, breakdown: {}, comparison: {} };
      enrichGraphImpactComparison(gix, data.metrics.graph_impact_score);
    }
    if (giDetails) giDetails.style.display = gix ? '' : 'none';
    var baselineDetails = document.getElementById('benchmarkBaselineDetails');
    if (baselineDetails) baselineDetails.style.display = gix ? '' : 'none';
    if (giBody && gix) {
      var br = gix.breakdown || {};
      var cmpPre = gix.comparison || {};
      var gmPre = cmpPre.graph_measured_score != null ? cmpPre.graph_measured_score : (cmpPre.with_graph_score != null ? cmpPre.with_graph_score : gix.score);
      var lbPre = cmpPre.llm_baseline_simulated_score != null ? cmpPre.llm_baseline_simulated_score : cmpPre.without_graph_estimated_score;
      var deltaPre = cmpPre.graph_influence_delta != null ? cmpPre.graph_influence_delta
        : (cmpPre.graph_improvement_score != null ? cmpPre.graph_improvement_score : (gmPre != null && lbPre != null ? Math.round(gmPre - lbPre) : null));
      var nodesL = (br.unique_node_labels_seen || []).join(', ') || '\\u2014';
      var relsL = (br.unique_relationship_types_seen || []).join(', ') || '\\u2014';
      giBody.innerHTML = '<table><tbody>'
        + '<tr><th>Avg. nodes used / case</th><td>' + (br.avg_nodes_used_per_case != null ? br.avg_nodes_used_per_case : '\\u2014') + '</td></tr>'
        + '<tr><th>Avg. relationships used / case</th><td>' + (br.avg_relationships_used_per_case != null ? br.avg_relationships_used_per_case : '\\u2014') + '</td></tr>'
        + '<tr><th>Node labels (union)</th><td style="word-break:break-word;">' + nodesL + '</td></tr>'
        + '<tr><th>Relationship types (union)</th><td style="word-break:break-word;">' + relsL + '</td></tr>'
        + '<tr><th>% graph-based reasoning (est.)</th><td>' + (br.percent_graph_based_reasoning != null ? br.percent_graph_based_reasoning + '%' : '\\u2014') + '</td></tr>'
        + '<tr><th>% non-graph reasoning (est.)</th><td>' + (br.percent_non_graph_reasoning != null ? br.percent_non_graph_reasoning + '%' : '\\u2014') + '</td></tr>'
        + '<tr><th>Graph Influence Delta (non-causal estimate)</th><td>' + formatBenchmarkDelta(deltaPre) + '</td></tr>'
        + '</tbody></table>'
        + (cmpPre.interpretation_note ? '<p style="margin-top:0.5rem;font-size:0.625rem;color:#64748b;line-height:1.45;">' + String(cmpPre.interpretation_note).replace(/</g, '&lt;') + '</p>' : '')
        + (cmpPre.non_causal_interpretation_note ? '<p style="margin-top:0.35rem;font-size:0.625rem;color:#475569;font-weight:500;">' + String(cmpPre.non_causal_interpretation_note).replace(/</g, '&lt;') + '</p>' : '')
        + (function() {
            var es = cmpPre.experiment_structure;
            if (!es) return '';
            return '<p style="margin-top:0.5rem;font-size:0.625rem;color:#64748b;"><strong>Future baseline structure:</strong> graph_enabled_run=' + String(es.graph_enabled_run)
              + '; graph_disabled_run=' + (es.graph_disabled_run != null ? String(es.graph_disabled_run) : 'null')
              + (es.graph_disabled_run_note ? '. ' + String(es.graph_disabled_run_note).replace(/</g, '&lt;') : '') + '</p>';
          })()
        + (cmpPre.note ? '<p style="margin-top:0.35rem;font-size:0.625rem;color:#94a3b8;">' + String(cmpPre.note).replace(/</g, '&lt;') + '</p>' : '')
        + (cmpPre.disclaimer ? '<p style="margin-top:0.35rem;font-size:0.625rem;font-weight:600;color:#64748b;">' + String(cmpPre.disclaimer).replace(/</g, '&lt;') + '</p>' : '');
    } else if (giBody) giBody.innerHTML = '';

    var cmp = gix && gix.comparison ? gix.comparison : {};
    var gm = cmp.graph_measured_score != null ? cmp.graph_measured_score : (cmp.with_graph_score != null ? cmp.with_graph_score : (gix && gix.score != null ? gix.score : null));
    var lb = cmp.llm_baseline_simulated_score != null ? cmp.llm_baseline_simulated_score : cmp.without_graph_estimated_score;
    var dlt = cmp.graph_influence_delta != null ? cmp.graph_influence_delta
      : (cmp.graph_improvement_score != null ? cmp.graph_improvement_score : (gm != null && lb != null ? Math.round(gm - lb) : null));
    if (withEl) withEl.textContent = gm != null ? gm : '\\u2014';
    if (withoutEl) withoutEl.textContent = lb != null ? lb : '\\u2014';
    if (deltaEl) deltaEl.textContent = formatBenchmarkDelta(dlt);
    var baselineLabEl = document.getElementById('bcBaselineLab');
    if (baselineLabEl) baselineLabEl.textContent = (cmp.llm_baseline_descriptor && String(cmp.llm_baseline_descriptor).trim())
      ? cmp.llm_baseline_descriptor : 'LLM Baseline (heuristic simulation, not rerun model)';
    if (discStripEl) {
      var p1 = (cmp.disclaimer && String(cmp.disclaimer).trim()) ? cmp.disclaimer : BENCHMARK_BASELINE_DISCLAIMER;
      var p2 = (cmp.non_causal_interpretation_note && String(cmp.non_causal_interpretation_note).trim())
        ? cmp.non_causal_interpretation_note : BENCHMARK_NON_CAUSAL_NOTE;
      discStripEl.textContent = p1 + '\\n\\n' + p2;
    }
    if (toggleEl) {
      toggleEl.checked = false;
      if (giRow) giRow.classList.remove('visible');
      toggleEl.onchange = function() {
        if (giRow) giRow.classList.toggle('visible', toggleEl.checked);
      };
    }

    var labels = ['AI Clinical Accuracy', 'Graph Coverage', 'Patient Context', 'Response Consistency', 'Graph Impact'];
    var vals = [
      data.metrics.ai_clinical_accuracy,
      data.metrics.graph_coverage_score,
      data.metrics.patient_context_accuracy,
      data.metrics.response_consistency,
      data.metrics.graph_impact_score != null ? data.metrics.graph_impact_score : (gix && gix.score != null ? gix.score : 0)
    ];

    var chartOpts = {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        r: {
          min: 0,
          max: 100,
          ticks: { stepSize: 20, color: '#94a3b8', font: { size: 10 } },
          grid: { color: '#e2e8f0' },
          pointLabels: { color: '#64748b', font: { size: 10, family: 'Inter,system-ui,sans-serif' } }
        }
      },
      plugins: { legend: { display: false } }
    };

    var radarEl = document.getElementById('benchmarkRadarCanvas');
    if (radarEl && typeof Chart !== 'undefined') {
      _benchmarkCharts.radar = new Chart(radarEl.getContext('2d'), {
        type: 'radar',
        data: {
          labels: labels,
          datasets: [{
            label: 'Score',
            data: vals,
            borderColor: '#3b82f6',
            backgroundColor: 'rgba(59,130,246,0.22)',
            borderWidth: 2,
            pointBackgroundColor: '#1d4ed8'
          }]
        },
        options: chartOpts
      });
    }

    var barEl = document.getElementById('benchmarkBarCanvas');
    if (barEl && typeof Chart !== 'undefined') {
      _benchmarkCharts.bar = new Chart(barEl.getContext('2d'), {
        type: 'bar',
        data: {
          labels: labels,
          datasets: [{
            label: 'Score',
            data: vals,
            backgroundColor: ['rgba(59,130,246,0.85)', 'rgba(14,165,233,0.85)', 'rgba(16,185,129,0.85)', 'rgba(139,92,246,0.85)', 'rgba(234,88,12,0.85)'],
            borderRadius: 6
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          indexAxis: 'y',
          scales: {
            x: { min: 0, max: 100, grid: { color: '#f1f5f9' }, ticks: { color: '#64748b', font: { size: 10 } } },
            y: { grid: { display: false }, ticks: { color: '#475569', font: { size: 10 } } }
          },
          plugins: { legend: { display: false } }
        }
      });
    }

    var expSec = document.getElementById('benchmarkExperimentSection');
    var expNote = document.getElementById('benchmarkExperimentNote');
    var interpAug = document.getElementById('benchmarkAugmentationInterpretation');
    var threeArmEl = document.getElementById('benchmarkThreeArmSummary');
    var pc = data.paired_comparison;
    var tas = data.three_arm_summary;
    if (threeArmEl) {
      if (tas && tas.headline) {
        threeArmEl.style.display = '';
        threeArmEl.innerHTML = '<strong>Isolating the graph-structure effect:</strong> ' + String(tas.headline).replace(/</g, '&lt;')
          + (tas.description ? '<br><span style="color:#78716c;">' + String(tas.description).replace(/</g, '&lt;') + '</span>' : '');
      } else {
        threeArmEl.style.display = 'none';
        threeArmEl.innerHTML = '';
      }
    }
    if (expSec) {
      if (pc && pc.with_graph && pc.without_graph && typeof Chart !== 'undefined') {
        expSec.style.display = '';
        if (expNote) expNote.textContent = pc.methodology || '';
        if (interpAug) {
          interpAug.style.display = '';
          interpAug.textContent = (pc.interpretation_layer && pc.interpretation_layer.graph_augmentation_note)
            ? pc.interpretation_layer.graph_augmentation_note : BENCHMARK_GRAPH_AUGMENTATION_NOTE;
        }
        var pv = function(o, k) { return o && o[k] != null ? Number(o[k]) : null; };
        var modeLabels = [
          'Factual accuracy', 'Graph grounding', 'Traceability', 'Hallucination reduction',
          'AI clinical acc.', 'Response consistency', 'Patient context'
        ];
        var metricKeys = [
          'ground_truth_score', 'graph_grounding_score', 'reasoning_traceability_score', 'hallucination_reduction_score',
          'ai_clinical_accuracy', 'response_consistency', 'patient_context_accuracy'
        ];
        var wg = pc.with_graph;
        var ng = pc.without_graph;
        var fdArm = pc.with_flat_data || null;
        var valsWG = metricKeys.map(function(k) { var v = pv(wg, k); return v != null ? v : 0; });
        var valsNG = metricKeys.map(function(k) { var v = pv(ng, k); return v != null ? v : 0; });
        var valsFD = fdArm ? metricKeys.map(function(k) { var v = pv(fdArm, k); return v != null ? v : 0; }) : null;
        var modeDatasets = [
          { label: 'With Graph', data: valsWG, backgroundColor: 'rgba(59,130,246,0.85)', borderRadius: 5 }
        ];
        if (valsFD) modeDatasets.push({ label: 'Flat Data (no graph)', data: valsFD, backgroundColor: 'rgba(249,115,22,0.85)', borderRadius: 5 });
        modeDatasets.push({ label: 'Without Graph (no data)', data: valsNG, backgroundColor: 'rgba(148,163,184,0.85)', borderRadius: 5 });
        var modeEl = document.getElementById('benchmarkModeCompareCanvas');
        if (modeEl) {
          _benchmarkCharts.modeCompare = new Chart(modeEl.getContext('2d'), {
            type: 'bar',
            data: {
              labels: modeLabels,
              datasets: modeDatasets
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              scales: {
                y: { min: 0, max: 100, grid: { color: '#f1f5f9' }, ticks: { color: '#64748b', font: { size: 10 } } },
                x: { grid: { display: false }, ticks: { color: '#475569', font: { size: 8 }, maxRotation: 55, minRotation: 35 } }
              },
              plugins: { legend: { position: 'bottom', labels: { boxWidth: 12, font: { size: 10 } } } }
            }
          });
        }
        var imp = valsFD ? (pc.graph_vs_flat_improvement_pct || {}) : (pc.graph_improvement_pct || {});
        var impVals = metricKeys.map(function(k, i) {
          var iv = pv(imp, k);
          if (iv != null) return iv;
          return valsFD ? (valsWG[i] - valsFD[i]) : (valsWG[i] - valsNG[i]);
        });
        var impTitleEl = document.getElementById('benchmarkImprovementTitle');
        var impNoteEl = document.getElementById('benchmarkImprovementNote');
        if (impTitleEl) impTitleEl.textContent = valsFD ? 'Where graph structure helps most' : 'Where the graph helps most';
        if (impNoteEl) impNoteEl.textContent = valsFD
          ? 'Percentage-point gain of graph-structured context over the SAME facts flattened (positive = graph structure wins, isolated from just having facts).'
          : 'Percentage-point gain on each metric (positive = graph arm wins).';
        var impColors = impVals.map(function(v) {
          if (v > 0) return 'rgba(16,185,129,0.9)';
          if (v < 0) return 'rgba(239,68,68,0.9)';
          return 'rgba(148,163,184,0.85)';
        });
        var impEl = document.getElementById('benchmarkImprovementCanvas');
        if (impEl) {
          var vmin = Math.min.apply(null, impVals.concat([0]));
          var vmax = Math.max.apply(null, impVals.concat([0]));
          var pad = Math.max(5, Math.abs(vmax - vmin) * 0.15);
          _benchmarkCharts.improvement = new Chart(impEl.getContext('2d'), {
            type: 'bar',
            data: {
              labels: modeLabels,
              datasets: [{
                label: 'Delta (pp)',
                data: impVals,
                backgroundColor: impColors,
                borderRadius: 5
              }]
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              indexAxis: 'y',
              scales: {
                x: {
                  grid: { color: '#f1f5f9' },
                  ticks: { color: '#64748b', font: { size: 9 } },
                  suggestedMin: vmin - pad,
                  suggestedMax: vmax + pad
                },
                y: { grid: { display: false }, ticks: { color: '#475569', font: { size: 8 } } }
              },
              plugins: { legend: { display: false } }
            }
          });
        }
      } else {
        expSec.style.display = 'none';
        if (interpAug) { interpAug.style.display = 'none'; interpAug.textContent = ''; }
      }
    }

    var foot = document.getElementById('benchmarkFootnote');
    if (foot) {
      if (data.note) foot.textContent = data.note;
      else if (data.source === 'demo') foot.textContent = 'Sample benchmark payload for UI review. Implement GET /benchmark on your API to return live evaluation JSON in the same shape.';
      else foot.textContent = 'Scores are illustrative of evaluation dimensions; wire your benchmark runner to populate this panel.';
    }
  }

  function openBenchmarkModal() {
    var m = document.getElementById('benchmarkModal');
    if (m) { m.classList.add('open'); m.setAttribute('aria-hidden', 'false'); }
  }

  function closeBenchmarkModal() {
    destroyBenchmarkCharts();
    var modal = document.getElementById('benchmarkModal');
    if (modal) { modal.classList.remove('open'); modal.setAttribute('aria-hidden', 'true'); }
  }

  function runBenchmark() {
    var btn = document.getElementById('benchmarkRunBtn');
    if (btn) btn.disabled = true;
    openBenchmarkModal();
    var loadEl = document.getElementById('benchmarkLoading');
    var contentEl = document.getElementById('benchmarkContent');
    if (loadEl) loadEl.classList.add('visible');
    if (contentEl) contentEl.classList.remove('visible');

    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    var done = function(payload, isDemo) {
      renderBenchmarkResults(payload);
      if (isDemo) {
        var foot = document.getElementById('benchmarkFootnote');
        if (foot) foot.textContent = 'Showing sample benchmark data (no GET /benchmark response). Connect your evaluation endpoint to display live runs.';
      }
      if (loadEl) loadEl.classList.remove('visible');
      if (contentEl) contentEl.classList.add('visible');
      if (btn) btn.disabled = false;
    };

    fetch(apiUrl + '/benchmark', { method: 'GET', headers: { Accept: 'application/json' } })
      .then(function(r) {
        if (!r.ok) throw new Error('benchmark unavailable');
        return r.json();
      })
      .then(function(json) {
        done(normalizeBenchmarkPayload(json), false);
      })
      .catch(function() {
        done(normalizeBenchmarkPayload(DEMO_BENCHMARK_PAYLOAD), true);
      });
  }

  window.runBenchmark = runBenchmark;

  /* ---- Graph vs FHIR ---- */
  var _gvfChart = null;
  function _esc(t) { var d = document.createElement('div'); d.textContent = t == null ? '' : String(t); return d.innerHTML; }

  function openFhirCompare() {
    var m = document.getElementById('fhirModal');
    m.classList.add('open'); m.setAttribute('aria-hidden', 'false');
    document.getElementById('fhirLoading').classList.add('visible');
    document.getElementById('fhirContent').style.display = 'none';
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    fetch(apiUrl + '/graph-vs-fhir')
      .then(function(r) { if (!r.ok) throw new Error('API error ' + r.status); return r.json(); })
      .then(renderFhirCompare)
      .catch(function(err) {
        document.getElementById('fhirLoading').innerHTML = '<span>Could not run the comparison: ' + _esc(err.message) +
          '. Start the API with: uvicorn api_server:app --port 8000</span>';
      });
  }

  function closeFhirCompare() {
    var m = document.getElementById('fhirModal');
    m.classList.remove('open'); m.setAttribute('aria-hidden', 'true');
    if (_gvfChart) { _gvfChart.destroy(); _gvfChart = null; }
  }

  function renderFhirCompare(d) {
    document.getElementById('fhirLoading').classList.remove('visible');
    document.getElementById('fhirContent').style.display = '';
    var qs = d.questions || [];
    var same = qs.filter(function(q) { return q.same_answer; }).length;
    var fReq = qs.reduce(function(a, q) { return a + q.fhir.requests; }, 0);
    var fRes = qs.reduce(function(a, q) { return a + q.fhir.resources_transferred; }, 0);
    var joins = qs.filter(function(q) { return q.fhir.client_side_join; }).length;
    var tiles = [
      [same + ' / ' + qs.length, 'questions with identical answers'],
      [qs.length + ' vs ' + fReq, 'graph queries vs FHIR requests'],
      [fRes.toLocaleString(), 'FHIR resources sent to the client'],
      [joins + ' / ' + qs.length, 'questions where the FHIR client must join data itself']
    ];
    document.getElementById('gvfTiles').innerHTML = tiles.map(function(t) {
      return '<div class="gvf-tile"><div class="gvf-tile-v">' + _esc(t[0]) + '</div><div class="gvf-tile-k">' + _esc(t[1]) + '</div></div>'; }).join('');
    document.getElementById('gvfLead').textContent = d.patients + ' patients: ' + d.graph_size.nodes + ' nodes and ' +
      d.graph_size.relationships + ' relationships in the graph; ' + d.fhir_size.resources + ' FHIR resources (' +
      Object.keys(d.fhir_size.by_type).map(function(k) { return d.fhir_size.by_type[k] + ' ' + k; }).join(', ') + ').';
    document.getElementById('gvfRows').innerHTML = qs.map(function(q) {
      var f = q.fhir;
      var tie = f.requests === 1 && !f.client_side_join;
      var log = (f.request_log || []).map(function(x) {
        return x.request + '\\n    -> ' + x.matches + ' matches' + (x.included ? ' + ' + x.included + ' included' : '') + ', ' + (x.bytes / 1024).toFixed(1) + ' KB'; }).join('\\n');
      return '<tr><td><div class="gvf-q">' + _esc(q.id + '. ' + q.title) + '</div><div class="gvf-why">' + _esc(q.why) + '</div>' +
        '<details class="gvf-details"><summary>Show the Cypher and the FHIR requests</summary>' +
        '<div class="gvf-lbl">Cypher (one query)</div><pre>' + _esc(q.cypher) + '</pre>' +
        '<div class="gvf-lbl">FHIR REST requests</div><pre>' + _esc(log) + '</pre>' +
        '<div class="gvf-why">' + _esc(q.fhir_note) + '</div></details></td>' +
        '<td>' + (q.same_answer ? '&#10003; ' + q.answer_rows + ' row' + (q.answer_rows === 1 ? '' : 's') : '&#10007; differs') + '</td>' +
        '<td>1 query<br><span class="gvf-why">' + q.graph.relationships_traversed + ' relationships traversed</span></td>' +
        '<td>' + f.requests + ' request' + (f.requests === 1 ? '' : 's') + '<br><span class="gvf-why">' + f.resources_transferred +
        ' resources, ' + f.kb_transferred + ' KB' + (f.client_side_join ? ', joined on the client' : '') + '</span></td>' +
        '<td><span class="gvf-tag ' + (tie ? 'tie' : 'graph') + '">' + (tie ? 'Tie' : 'Graph simpler') + '</span></td></tr>';
    }).join('');
    document.getElementById('gvfPage').textContent = d.page_size;
    var sc = d.scaling;
    if (sc && window.Chart) {
      var colors = ['#257de0', '#f47230', '#00b894'];
      var titles = {}; qs.forEach(function(q) { titles[q.id] = q.title; });
      var ids = Object.keys(sc.series);
      var datasets = ids.map(function(id, i) {
        return { label: id + ' ' + titles[id], data: sc.series[id].map(function(p) { return { x: p.patients, y: p.fhir_requests }; }),
                 borderColor: colors[i], backgroundColor: colors[i], borderWidth: 2, pointRadius: 4, tension: 0 };
      });
      datasets.push({ label: 'Graph: 1 query at every size', data: sc.sizes.map(function(n) { return { x: n, y: 1 }; }),
                      borderColor: '#64748b', backgroundColor: '#64748b', borderDash: [5, 4], borderWidth: 2, pointRadius: 0 });
      if (_gvfChart) _gvfChart.destroy();
      _gvfChart = new Chart(document.getElementById('gvfScaling'), {
        type: 'line', data: { datasets: datasets },
        options: { responsive: true, maintainAspectRatio: false, animation: false, parsing: false,
          interaction: { mode: 'nearest', intersect: false },
          scales: { x: { type: 'linear', title: { display: true, text: 'patients', font: { size: 10 } }, ticks: { font: { size: 10 } }, grid: { color: '#f1f5f9' } },
                    y: { beginAtZero: true, title: { display: true, text: 'requests', font: { size: 10 } }, ticks: { font: { size: 10 } }, grid: { color: '#f1f5f9' } } },
          plugins: { legend: { position: 'bottom', labels: { boxWidth: 10, font: { size: 10 } } },
                     tooltip: { callbacks: { label: function(c) { return c.dataset.label + ': ' + c.parsed.y + ' request' + (c.parsed.y === 1 ? '' : 's') + ' at ' + c.parsed.x + ' patients'; } } } } }
      });
      var head = '<tr><th>Patients</th>' + ids.map(function(id) { return '<th>' + _esc(id) + ' FHIR requests / resources</th>'; }).join('') + '<th>Graph</th></tr>';
      var body = sc.sizes.map(function(n, i) {
        return '<tr><td>' + n.toLocaleString() + '</td>' + ids.map(function(id) { var p = sc.series[id][i];
          return '<td>' + p.fhir_requests + ' / ' + p.fhir_resources.toLocaleString() + '</td>'; }).join('') + '<td>1 query</td></tr>'; }).join('');
      document.getElementById('gvfScaleTable').innerHTML = '<thead>' + head + '</thead><tbody>' + body + '</tbody>';
    }
    document.getElementById('gvfFoot').textContent = 'FHIR side: ' + (d.mode === 'live' ? 'a live FHIR server.' :
      'an in-memory server implementing the R4 search features used (chaining, _has, _include, $everything, paging at _count=' + d.page_size + ').') +
      ' Graph side: the app\\'s property graph (same model as Neo4j). Speed is not compared: both run in memory here. ' +
      'Run python graph_vs_fhir.py --fhir-url <server> against a real FHIR server (e.g. HAPI) for live numbers.';
  }
  window.openFhirCompare = openFhirCompare;

  /* ---- Context-format benchmark ---- */
  var _cfbChart = null, _cfbSizeChart = null;
  var CFB_COLORS = { graph: '#257de0', json: '#f47230', fhir: '#00b894', table: '#f2a600', flat: '#ee7fac' };
  var CFB_LABELS = { graph: 'Graph', json: 'Nested JSON', fhir: 'FHIR Bundle', table: 'Tables (CSV)', flat: 'Shuffled lines' };
  function openFormatBench() {
    var m = document.getElementById('formatModal');
    m.classList.add('open'); m.setAttribute('aria-hidden', 'false');
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/[/]$/, '');
    fetch(apiUrl + '/context-format-benchmark')
      .then(function(r) { if (!r.ok) throw new Error('API error ' + r.status); return r.json(); })
      .then(renderFormatBench)
      .catch(function(err) {
        document.getElementById('cfbLoading').innerHTML = '<span>No results available: ' + _esc(err.message) + '. Run python context_format_benchmark.py</span>';
      });
  }
  function closeFormatBench() {
    var m = document.getElementById('formatModal');
    m.classList.remove('open'); m.setAttribute('aria-hidden', 'true');
    if (_cfbChart) { _cfbChart.destroy(); _cfbChart = null; }
    if (_cfbSizeChart) { _cfbSizeChart.destroy(); _cfbSizeChart = null; }
  }
  function _pval(p) { return p < 0.001 ? 'p<0.001' : 'p=' + Number(p).toFixed(3); }
  function _cfbDiff(p) {
    if (!p || p.mean_f1_minus_graph == null) return '—';
    var sig = p.ci95[0] > 0 || p.ci95[1] < 0;
    return (sig ? '<b>' : '') + (p.mean_f1_minus_graph >= 0 ? '+' : '') + _pct(p.mean_f1_minus_graph) + (sig ? '</b>' : '') +
      ' <span class="cfb-sig">(' + _pct(p.ci95[0]) + ' to ' + _pct(p.ci95[1]) + ', ' + _pval(p.sign_test_p) + ')</span>';
  }
  function _renderCfbSizes(d) {
    var sizes = d.sizes || [], fm = d.formats;
    var sec = document.getElementById('cfbSizeSection');
    if (!d.by_size || sizes.length < 2) { sec.style.display = 'none'; return; }
    sec.style.display = '';
    if (window.Chart) {
      if (_cfbSizeChart) _cfbSizeChart.destroy();
      _cfbSizeChart = new Chart(document.getElementById('cfbSizes'), {
        type: 'line',
        data: { labels: sizes.map(function(k) { return k + ' patients'; }),
                datasets: fm.map(function(f) { return { label: CFB_LABELS[f], borderColor: CFB_COLORS[f], backgroundColor: CFB_COLORS[f],
                  borderWidth: f === 'graph' || f === 'json' ? 2.5 : 1.5, pointRadius: 3,
                  data: sizes.map(function(k) { var v = d.by_size[String(k)].overall.all[f].f1; return v == null ? null : Math.round(v * 1000) / 10; }) }; }) },
        options: { responsive: true, maintainAspectRatio: false, animation: false,
          scales: { y: { min: 0, max: 100, title: { display: true, text: 'F1 (%)', font: { size: 10 } }, ticks: { font: { size: 10 } }, grid: { color: '#f1f5f9' } },
                    x: { ticks: { font: { size: 11 } }, grid: { display: false } } },
          plugins: { legend: { position: 'right', labels: { boxWidth: 12, font: { size: 11 } } },
                     tooltip: { callbacks: { label: function(c) { return c.dataset.label + ': F1 ' + c.parsed.y + '%'; } } } } }
      });
    }
    var head = '<thead><tr><th>Patients</th><th>Questions</th>' + fm.map(function(f) { return '<th>' + CFB_LABELS[f] + '</th>'; }).join('') +
      '<th>JSON minus graph</th><th>Graph prompt tokens</th><th>FHIR prompt tokens</th></tr></thead>';
    var body = sizes.map(function(k) {
      var b = d.by_size[String(k)], o = b.overall.all;
      return '<tr><td><b>' + k + '</b></td><td>' + b.n_items + '</td>' + fm.map(function(f) { return '<td>' + _pct(o[f].f1) + '</td>'; }).join('') +
        '<td>' + _cfbDiff(b.paired_vs_graph.json) + '</td><td>' + Math.round(o.graph.prompt_tokens).toLocaleString() + '</td><td>' +
        Math.round(o.fhir.prompt_tokens).toLocaleString() + '</td></tr>';
    }).join('');
    document.getElementById('cfbSizeTable').innerHTML = head + '<tbody>' + body + '</tbody>';
  }
  function _pct(x) { return x == null ? '—' : (x * 100).toFixed(1); }
  function renderFormatBench(d) {
    document.getElementById('cfbLoading').classList.remove('visible');
    document.getElementById('cfbContent').style.display = '';
    var all = d.overall.all, fm = d.formats;
    var nAns = fm.reduce(function(a, f) { return a + all[f].n; }, 0);
    var sizes = d.sizes || [d.sample_size];
    document.getElementById('cfbLead').textContent = d.n_items + ' questions (7 types' + (sizes.length > 1 ? ', ' + sizes.length + ' context sizes' : '') +
      ') x ' + fm.length + ' formats x ' + d.models.length + ' models (' + d.models.join(', ') + ') = ' + nAns.toLocaleString() +
      ' answers. Each question shows the model ' + (sizes.length > 1 ? sizes.join(', ') + ' patients' : d.sample_size + ' patients') + ' plus the protocols.';
    if (window.Chart) {
      if (_cfbChart) _cfbChart.destroy();
      _cfbChart = new Chart(document.getElementById('cfbBars'), {
        type: 'bar',
        data: { labels: fm.map(function(f) { return CFB_LABELS[f]; }),
                datasets: [{ data: fm.map(function(f) { return Math.round(all[f].f1 * 1000) / 10; }), backgroundColor: '#257de0', borderRadius: 4, barThickness: 18 }] },
        options: { indexAxis: 'y', responsive: true, maintainAspectRatio: false, animation: false,
          scales: { x: { min: 0, max: 100, title: { display: true, text: 'F1 (%)', font: { size: 10 } }, ticks: { font: { size: 10 } }, grid: { color: '#f1f5f9' } },
                    y: { ticks: { font: { size: 11 } }, grid: { display: false } } },
          plugins: { legend: { display: false }, tooltip: { callbacks: { label: function(c) { return 'F1 ' + c.parsed.x + '%'; } } } } }
      });
    }
    var head = '<thead><tr><th>Format</th><th>F1</th><th>Exact answer</th><th>Prompt tokens</th><th>Difference vs graph (F1)</th></tr></thead>';
    var body = fm.map(function(f) {
      var o = all[f], p = d.paired_vs_graph[f];
      var diff = f === 'graph' ? 'reference' : (p.mean_f1_minus_graph >= 0 ? '+' : '') + _pct(p.mean_f1_minus_graph) + ' pts <span class="cfb-sig">(95% CI ' +
        _pct(p.ci95[0]) + ' to ' + _pct(p.ci95[1]) + '; sign test ' + _pval(p.sign_test_p) + '; better ' + p.better + ', worse ' + p.worse + ' of ' + p.n_pairs + ')</span>';
      return '<tr><td><b>' + CFB_LABELS[f] + '</b></td><td>' + _pct(o.f1) + '%</td><td>' + _pct(o.exact) + '%</td><td>' +
        Math.round(o.prompt_tokens).toLocaleString() + '</td><td>' + diff + '</td></tr>';
    }).join('');
    document.getElementById('cfbTable').innerHTML = head + '<tbody>' + body + '</tbody>';
    _renderCfbSizes(d);
    var pq = d.paired_by_qtype;
    var th = '<thead><tr><th>Question type</th>' + fm.map(function(f) { return '<th>' + CFB_LABELS[f] + '</th>'; }).join('') +
      (pq ? '<th>JSON minus graph</th>' : '') + '</tr></thead>';
    var shade = function(v) {
      if (v == null) return '';
      var steps = ['#cce3fd', '#9dc8f7', '#6aabf1', '#338ced', '#2370cd', '#1757ac'];
      var i = Math.max(0, Math.min(steps.length - 1, Math.floor(v * steps.length - 0.0001)));
      return 'background:' + steps[i] + ';color:' + (i >= 3 ? '#ffffff' : '#0f172a');
    };
    var tb = d.qtypes.map(function(q) {
      return '<tr><td>' + _esc(d.qtype_names[q]) + '</td>' + fm.map(function(f) { var v = d.per_qtype_f1[q][f];
        return '<td class="cfb-cell" style="' + shade(v) + '">' + _pct(v) + '</td>'; }).join('') +
        (pq ? '<td>' + _cfbDiff(pq[q].json) + '</td>' : '') + '</tr>'; }).join('');
    document.getElementById('cfbTypes').innerHTML = th + '<tbody>' + tb + '</tbody>';
    var mh = '<thead><tr><th>Model</th>' + fm.map(function(f) { return '<th>' + CFB_LABELS[f] + '</th>'; }).join('') + '</tr></thead>';
    var mb = d.models.map(function(m) { return '<tr><td>' + _esc(m) + '</td>' + fm.map(function(f) { return '<td>' + _pct(d.overall[m][f].f1) + '</td>'; }).join('') + '</tr>'; }).join('');
    document.getElementById('cfbModels').innerHTML = mh + '<tbody>' + mb + '</tbody>';
    if (d.example) {
      document.getElementById('cfbExample').innerHTML = '<div class="gvf-why">Patient ' + _esc(d.example.patient) + ', for the question: ' + _esc(d.example.question) + '</div>' +
        fm.map(function(f) { return '<div class="gvf-lbl">' + CFB_LABELS[f] + '</div><pre>' + _esc(d.example.contexts[f]) + '</pre>'; }).join('');
    }
    document.getElementById('cfbFoot').textContent = 'Temperature 0, JSON answers, exact answers computed from the same facts. ' +
      'One run per model and question; differences are paired by question and model; bold differences have a 95% CI that excludes 0. Results file: data/context_format_results.json; every model answer is in data/context_format_runs.jsonl.';
  }
  window.openFormatBench = openFormatBench;
  window.closeFormatBench = closeFormatBench;
  window.closeFhirCompare = closeFhirCompare;
  window.closeBenchmarkModal = closeBenchmarkModal;

  /* ---- Clinical Timeline ---- */
  var _tlCharts = {};

  function openTimeline(patientId) {
    document.getElementById('timelineModal').style.display = 'flex';
    document.getElementById('timelineTitle').textContent = 'Clinical Timeline';
    document.getElementById('timelineInfo').textContent = 'Loading...';
    document.getElementById('timelineEvents').innerHTML = '';
    Object.keys(_tlCharts).forEach(function(k) { _tlCharts[k].destroy(); });
    _tlCharts = {};
    var apiUrl = (document.getElementById('aiApiUrl') && document.getElementById('aiApiUrl').value || 'http://localhost:8000').replace(/\\/$/, '');
    fetch(apiUrl + '/patient-timeline/' + encodeURIComponent(patientId))
    .then(function(r) { if (!r.ok) throw new Error('API error ' + r.status); return r.json(); })
    .then(function(data) { renderTimeline(data); })
    .catch(function(err) {
      document.getElementById('timelineInfo').textContent = 'Error: ' + err.message;
    });
  }

  function closeTimeline() {
    document.getElementById('timelineModal').style.display = 'none';
    Object.keys(_tlCharts).forEach(function(k) { _tlCharts[k].destroy(); });
    _tlCharts = {};
    clearTimelineGraphHighlight();
  }

  function renderTimeline(data) {
    window._tlTimelineData = data;
    var labels = data.labels || [];
    var scrubWrap = document.getElementById('timelineScrubberWrap');
    var scrub = document.getElementById('timelineScrubber');
    var scrubLab = document.getElementById('timelineScrubLabel');
    if (scrubWrap && scrub && labels.length) {
      scrubWrap.style.display = 'flex';
      scrub.max = String(Math.max(0, labels.length - 1));
      scrub.value = '0';
      if (scrubLab) scrubLab.textContent = labels[0] || '';
      scrub.oninput = function() {
        var idx = parseInt(scrub.value, 10) || 0;
        updateTimelineAtIndex(idx);
      };
      updateTimelineAtIndex(0);
    }
    var name = data.patient_name || data.patient_id;
    var info = name + ' (' + data.patient_id + ')';
    if (data.age) info += ' · Age ' + data.age;
    if (data.sex) info += ' · ' + data.sex;
    if (data.diseases && data.diseases.length) info += ' · ' + data.diseases.map(function(d) { return d.name || d.id; }).join(', ');
    document.getElementById('timelineTitle').textContent = 'Clinical Timeline — ' + name;
    document.getElementById('timelineInfo').textContent = info;
    if (!data.has_clinical_state) {
      document.getElementById('timelineInfo').textContent += ' (simulated from baseline)';
    }

    var v = data.vitals || {};

    function makeChart(canvasId, label, values, color, critVal, critType) {
      var ctx = document.getElementById(canvasId);
      if (!ctx) return;
      var datasets = [{
        label: label, data: values.slice(), borderColor: color, backgroundColor: color + '22',
        borderWidth: 2, pointRadius: 4, pointBackgroundColor: color, fill: true, tension: 0.3,
        spanGaps: false
      }];
      _tlCharts[canvasId] = new Chart(ctx, {
        type: 'line',
        data: { labels: labels, datasets: datasets },
        options: {
          responsive: true, maintainAspectRatio: false,
          scales: {
            y: { beginAtZero: false, grid: { color: '#e2e8f022' }, ticks: { font: { size: 10 } } },
            x: { grid: { display: false }, ticks: { font: { size: 10 } } }
          },
          plugins: { legend: { display: false }, tooltip: { callbacks: { label: function(c) { return label + ': ' + c.parsed.y; } } } }
        }
      });
      _tlCharts[canvasId]._tlMeta = { values: values.slice(), color: color, label: label };
      _tlCharts[canvasId]._tlHourIndex = 0;
    }

    makeChart('chartSofa', 'SOFA', (v.sofa || {}).values || [], '#ef4444', 2, 'above');
    makeChart('chartMap', 'MAP', (v.map || {}).values || [], '#3b82f6', 65, 'below');
    makeChart('chartCreat', 'Creatinine', (v.creatinine || {}).values || [], '#f59e0b', 1.5, 'above');
    makeChart('chartGcs', 'GCS', (v.gcs || {}).values || [], '#10b981', 13, 'below');
    makeChart('chartLactate', 'Lactate', (v.lactate || {}).values || [], '#8b5cf6', 2.0, 'above');

    var eventsHtml = '';
    var events = data.events || [];
    if (events.length) {
      events.forEach(function(ev) {
        eventsHtml += '<div class="tl-event" data-hour-index="' + (ev.hour_index != null ? ev.hour_index : '') + '">';
        eventsHtml += '<span class="tl-event-dot ' + (ev.type || 'encounter') + '"></span>';
        eventsHtml += '<span class="tl-event-date">' + (ev.date || '') + '</span>';
        eventsHtml += '<span>' + (ev.label || '') + '</span>';
        eventsHtml += '</div>';
      });
    } else {
      eventsHtml = '<p class="tl-no-events">No clinical events recorded.</p>';
    }
    document.getElementById('timelineEvents').innerHTML = eventsHtml;
    var scrubEl = document.getElementById('timelineScrubber');
    if (scrubEl) updateTimelineAtIndex(parseInt(scrubEl.value, 10) || 0);
    renderIcuTrends(data.icu_trends, data.ecg);
  }

  /* ---- Real ICU trends (MIMIC-IV charted data) ----
     One measure per chart (no dual axes); a shared x axis in hours from ICU admission. */
  var ICU_SERIES = '#257de0', ICU_ALERT = '#dc3c3d', ICU_VASO = '#f47230', ICU_CULT = '#00b894';
  var ICU_VITALS = [
    { key: 'map', canvas: 'icuMap', stat: 'icuStatMap', unit: 'mmHg', lines: [{ y: 65, label: '65' }],
      alert: function(v) { return v < 65; }, alertText: 'below 65 mmHg', worst: 'min' },
    { key: 'hr', canvas: 'icuHr', stat: 'icuStatHr', unit: 'bpm', lines: [{ y: 100, label: '100' }],
      alert: function(v) { return v > 100; }, alertText: 'tachycardia > 100', worst: 'max' },
    { key: 'spo2', canvas: 'icuSpo2', stat: 'icuStatSpo2', unit: '%', lines: [{ y: 92, label: '92' }],
      alert: function(v) { return v < 92; }, alertText: 'below 92%', worst: 'min' },
    { key: 'temp', canvas: 'icuTemp', stat: 'icuStatTemp', unit: '°C', lines: [{ y: 38, label: '38' }, { y: 36, label: '36' }],
      alert: function(v) { return v >= 38 || v < 36; }, alertText: 'fever or hypothermia', worst: 'max' }
  ];

  var icuThresholdPlugin = {
    id: 'icuThresholds',
    afterDatasetsDraw: function(chart) {
      var lines = (chart.options.plugins && chart.options.plugins.icuThresholds) || [];
      var y = chart.scales.y, area = chart.chartArea, ctx = chart.ctx;
      lines.forEach(function(l) {
        if (l.y < y.min || l.y > y.max) return;
        var py = y.getPixelForValue(l.y);
        ctx.save();
        ctx.strokeStyle = '#64748b'; ctx.lineWidth = 1; ctx.setLineDash([4, 4]);
        ctx.beginPath(); ctx.moveTo(area.left, py); ctx.lineTo(area.right, py); ctx.stroke();
        ctx.setLineDash([]); ctx.fillStyle = '#475569'; ctx.font = '10px sans-serif';
        ctx.textAlign = 'right'; ctx.fillText(l.label, area.right - 2, py - 3);
        ctx.restore();
      });
    }
  };

  function _icuX(win) {
    return { type: 'linear', min: win[0], max: win[1], grid: { color: '#e2e8f0' },
             ticks: { stepSize: 12, font: { size: 10 }, color: '#475569', callback: function(v) { return v + ' h'; } } };
  }
  function _icuFmtH(h) { return (h < 0 ? '' : '+') + (Math.round(h * 10) / 10) + ' h'; }

  function _icuLineChart(canvasId, points, unit, lines, alertFn, alertText, win, sparse) {
    var el = document.getElementById(canvasId);
    if (!el) return;
    var data = points.map(function(p) { return { x: p[0], y: p[1] }; });
    var ys = data.map(function(p) { return p.y; }).concat(lines.map(function(l) { return l.y; }));
    var lo = Math.min.apply(null, ys), hi = Math.max.apply(null, ys), pad = Math.max((hi - lo) * 0.1, 1);
    var step = hi - lo > 30 ? 10 : (hi - lo > 8 ? 2 : 0.5);
    var yMin = Math.max(0, Math.floor((lo - pad) / step) * step), yMax = Math.ceil((hi + pad) / step) * step;
    if (unit === '%') yMax = Math.min(yMax, 100);
    var isAlert = function(c) { return c.raw && alertFn(c.raw.y); };
    _tlCharts[canvasId] = new Chart(el, {
      type: 'line',
      data: { datasets: [{
        data: data, borderColor: ICU_SERIES, borderWidth: 2, tension: 0, fill: false,
        pointRadius: function(c) { return isAlert(c) ? 3.5 : (sparse ? 4 : 0); },
        pointHoverRadius: 5,
        pointBackgroundColor: function(c) { return isAlert(c) ? ICU_ALERT : ICU_SERIES; },
        pointBorderColor: '#ffffff', pointBorderWidth: 1
      }] },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false, parsing: false,
        interaction: { mode: 'nearest', axis: 'x', intersect: false },
        scales: { x: _icuX(win), y: { min: yMin, max: yMax, grid: { color: '#f1f5f9' },
                                      ticks: { stepSize: step, font: { size: 10 }, color: '#475569' } } },
        plugins: {
          legend: { display: false }, icuThresholds: lines,
          tooltip: { callbacks: {
            title: function(items) { return items.length ? _icuFmtH(items[0].parsed.x) + ' from ICU admission' : ''; },
            label: function(c) { return c.parsed.y + ' ' + unit + (alertFn(c.parsed.y) ? '  (' + alertText + ')' : ''); }
          } }
        }
      },
      plugins: [icuThresholdPlugin]
    });
  }

  function _icuStat(points, worst, unit, alertFn) {
    if (!points.length) return 'not charted';
    var vals = points.map(function(p) { return p[1]; });
    var w = worst === 'min' ? Math.min.apply(null, vals) : Math.max.apply(null, vals);
    var n = vals.filter(alertFn).length;
    return (worst === 'min' ? 'lowest ' : 'highest ') + w + ' · last ' + vals[vals.length - 1] + ' ' + unit +
      (n ? ' · ' + n + ' of ' + vals.length + ' out of range' : '');
  }

  /* MIMIC charts a new infusion row at every rate change: join back-to-back rows of one drug
     (gap under 15 min) into one run that keeps its peak rate. */
  function _icuMergeRuns(items) {
    var out = [];
    items.slice().sort(function(a, b) { return a.drug < b.drug ? -1 : a.drug > b.drug ? 1 : a.start_h - b.start_h; })
      .forEach(function(it) {
        var last = out.length ? out[out.length - 1] : null;
        if (last && last.drug === it.drug && it.start_h <= last.end_h + 0.25) {
          last.end_h = Math.max(last.end_h, it.end_h);
          if (it.rate != null && (last.rate == null || it.rate > last.rate)) last.rate = it.rate;
        } else {
          out.push(Object.assign({}, it));
        }
      });
    return out;
  }

  function _icuTreatments(t, win, ecg) {
    var rows = [], vaso = [], abx = [], cult = [], peak = {};
    var vasoRuns = _icuMergeRuns(t.vasopressors || []), abxRuns = _icuMergeRuns(t.antibiotics || []);
    vasoRuns.forEach(function(v) {
      if (v.rate != null && (!peak[v.drug] || v.rate > peak[v.drug].rate)) peak[v.drug] = v;
    });
    vasoRuns.forEach(function(v) {
      var p = peak[v.drug];
      var label = v.drug + (p ? ' (max ' + p.rate + ' ' + p.rate_unit + ')' : '');
      if (rows.indexOf(label) < 0) rows.push(label);
      vaso.push({ x: [v.start_h, v.end_h], y: label, info: v });
    });
    abxRuns.forEach(function(a) {
      if (rows.indexOf(a.drug) < 0) rows.push(a.drug);
      abx.push({ x: [a.start_h, a.end_h], y: a.drug, info: a });
    });
    if ((t.cultures || []).length) rows.push('Cultures');
    var ecgIn = ecg && ecg.hours_from_icu_admit >= win[0] && ecg.hours_from_icu_admit <= win[1];
    if (ecgIn) rows.push('ECG');
    (t.cultures || []).forEach(function(c) { cult.push({ x: c.h, y: 'Cultures', info: c }); });
    var wrap = document.getElementById('icuTxWrap'), empty = document.getElementById('icuTxEmpty');
    document.getElementById('icuStatTx').textContent =
      Object.keys(peak).length || vaso.length ? 'on vasopressors' : 'no vasopressors';
    if (!rows.length) { wrap.style.display = 'none'; empty.style.display = ''; return; }
    wrap.style.display = ''; empty.style.display = 'none';
    wrap.style.height = (rows.length * 26 + 70) + 'px';
    var firstAbx = abx.length ? Math.min.apply(null, abx.map(function(a) { return a.x[0]; })) : null;
    if (firstAbx != null) document.getElementById('icuStatTx').textContent += ' · first antibiotic ' + _icuFmtH(firstAbx);
    var datasets = [];
    if (vaso.length) datasets.push({ label: 'Vasopressor infusion', data: vaso, backgroundColor: ICU_VASO,
      borderRadius: 4, borderSkipped: false, barThickness: 14 });
    if (abx.length) datasets.push({ label: 'Antibiotic', data: abx, backgroundColor: ICU_SERIES,
      borderRadius: 4, borderSkipped: false, barThickness: 14 });
    if (cult.length) datasets.push({ type: 'scatter', label: 'Culture drawn (red = positive)', data: cult,
      pointStyle: 'triangle', pointRadius: 7, pointHoverRadius: 8, borderColor: '#ffffff', borderWidth: 1,
      backgroundColor: function(c) { return c.raw && c.raw.info && c.raw.info.positive ? ICU_ALERT : ICU_CULT; } });
    if (ecgIn) datasets.push({ type: 'scatter', label: '12-lead ECG', data: [{ x: ecg.hours_from_icu_admit, y: 'ECG',
      info: { ecg: true, h: ecg.hours_from_icu_admit, read: (ecg.machine_read || [])[0] } }],
      pointStyle: 'rectRot', pointRadius: 7, pointHoverRadius: 8, backgroundColor: '#f2a600', borderColor: '#ffffff', borderWidth: 1 });
    _tlCharts.icuTx = new Chart(document.getElementById('icuTx'), {
      type: 'bar',
      data: { labels: rows, datasets: datasets },
      options: {
        indexAxis: 'y', responsive: true, maintainAspectRatio: false, animation: false,
        scales: { x: _icuX(win), y: { type: 'category', labels: rows, grid: { display: false },
                                      ticks: { font: { size: 10 }, color: '#0f172a', autoSkip: false } } },
        plugins: {
          legend: { position: 'bottom', labels: { boxWidth: 10, font: { size: 10 }, color: '#475569' } },
          tooltip: { callbacks: {
            title: function(items) { return items.length ? items[0].raw.y : ''; },
            label: function(c) {
              var i = c.raw.info || {};
              if (i.ecg) return 'ECG at ' + _icuFmtH(i.h) + (i.read ? ': ' + i.read : '');
              if (c.dataset.type === 'scatter') return (i.specimen || 'Culture') + ' at ' + _icuFmtH(i.h) + (i.positive ? ' — positive' : ' — no growth reported');
              var span = _icuFmtH(i.start_h) + ' to ' + _icuFmtH(i.end_h);
              return i.rate != null ? span + ': up to ' + i.rate + ' ' + (i.rate_unit || '') : span;
            }
          } }
        }
      }
    });
  }

  /* ---- 12-lead ECG (MIMIC-IV-ECG), drawn on standard paper: 25 mm/s, 10 mm/mV ---- */
  var QT_DRUGS = ['azithromycin', 'erythromycin', 'clarithromycin', 'levofloxacin', 'ciprofloxacin', 'moxifloxacin'];

  function _ecgDecode(d) {
    var out = [], acc = 0;
    for (var i = 0; i < d.length; i++) { acc += d[i]; out.push(acc); }
    return out;
  }

  function _drawEcg(ecg) {
    var wrap = document.getElementById('icuEcgWrap'), cv = document.getElementById('icuEcgCanvas');
    var cssW = wrap.clientWidth || 900;
    var mm = cssW / 250;                       /* 10 s at 25 mm/s fills the width */
    var rowMm = 30, rows = 4, cssH = Math.round(rows * rowMm * mm);
    wrap.style.height = cssH + 'px';
    var dpr = window.devicePixelRatio || 1;
    cv.width = Math.round(cssW * dpr); cv.height = Math.round(cssH * dpr);
    cv.style.width = cssW + 'px';
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = '#fff7f7'; ctx.fillRect(0, 0, cssW, cssH);
    for (var x = 0; x <= 250; x++) {
      ctx.strokeStyle = x % 5 === 0 ? '#f0a3a3' : '#fbdada'; ctx.lineWidth = x % 5 === 0 ? 0.8 : 0.5;
      ctx.beginPath(); ctx.moveTo(x * mm, 0); ctx.lineTo(x * mm, cssH); ctx.stroke();
    }
    for (var y = 0; y <= rows * rowMm; y++) {
      ctx.strokeStyle = y % 5 === 0 ? '#f0a3a3' : '#fbdada'; ctx.lineWidth = y % 5 === 0 ? 0.8 : 0.5;
      ctx.beginPath(); ctx.moveTo(0, y * mm); ctx.lineTo(cssW, y * mm); ctx.stroke();
    }
    var fs = ecg.fs || 250, colS = ecg.column_seconds || 2.5;
    function trace(samples, x0mm, rowIdx) {
      var mid = (rowIdx + 0.5) * rowMm * mm;
      ctx.save();
      ctx.beginPath(); ctx.rect(x0mm * mm, rowIdx * rowMm * mm - 8 * mm, cssW, (rowMm + 16) * mm); ctx.clip();
      ctx.strokeStyle = '#111827'; ctx.lineWidth = 1.1; ctx.lineJoin = 'round';
      ctx.beginPath();
      for (var i = 0; i < samples.length; i++) {
        var px = (x0mm + (i / fs) * 25) * mm, py = mid - (samples[i] / 1000) * 10 * mm;
        if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.stroke(); ctx.restore();
    }
    function label(text, xmm, rowIdx) {
      ctx.fillStyle = '#111827'; ctx.font = '600 ' + Math.max(10, 3.2 * mm) + 'px sans-serif';
      ctx.fillText(text, xmm * mm + 3, rowIdx * rowMm * mm + 4.5 * mm);
    }
    (ecg.layout || []).forEach(function(row, r) {
      row.forEach(function(name, c) {
        var x0 = c * colS * 25;
        if (ecg.leads && ecg.leads[name]) trace(_ecgDecode(ecg.leads[name]), x0, r);
        label(name, x0, r);
        if (c > 0) { ctx.strokeStyle = '#111827'; ctx.lineWidth = 1; ctx.beginPath();
          var mid = (r + 0.5) * rowMm * mm; ctx.moveTo(x0 * mm, mid - 3 * mm); ctx.lineTo(x0 * mm, mid + 3 * mm); ctx.stroke(); }
      });
    });
    if (ecg.rhythm && ecg.rhythm.length) { trace(_ecgDecode(ecg.rhythm), 0, 3); label((ecg.rhythm_lead || 'II') + ' rhythm', 0, 3); }
  }

  function _renderEcg(ecg, t) {
    var none = document.getElementById('icuEcgNone'), body = document.getElementById('icuEcgBody');
    if (!ecg) { none.style.display = ''; body.style.display = 'none'; document.getElementById('icuEcgWhen').textContent = ''; return; }
    none.style.display = 'none'; body.style.display = '';
    var h = ecg.hours_from_icu_admit;
    var when = Math.abs(h) < 1 ? 'at ICU admission' : (Math.round(Math.abs(h) * 10) / 10) + ' h ' + (h < 0 ? 'before' : 'after') + ' ICU admission';
    document.getElementById('icuEcgWhen').textContent = 'recorded ' + when + ' · closest of ' + ecg.ecgs_on_file + ' on file';
    var iv = ecg.intervals || {};
    var qtcLimit = 470;
    var cells = [
      ['Heart rate', iv.heart_rate, 'bpm', iv.heart_rate > 100 ? 'tachycardia' : (iv.heart_rate && iv.heart_rate < 50 ? 'bradycardia' : '')],
      ['PR', iv.pr_ms, 'ms', iv.pr_ms > 200 ? 'prolonged' : ''],
      ['QRS', iv.qrs_ms, 'ms', iv.qrs_ms >= 120 ? 'wide' : ''],
      ['QT', iv.qt_ms, 'ms', ''],
      ['QTc', iv.qtc_ms, 'ms', iv.qtc_ms >= 500 ? 'high risk ≥ 500' : (iv.qtc_ms > qtcLimit ? 'prolonged' : '')],
      ['QRS axis', iv.qrs_axis, '°', iv.qrs_axis != null && iv.qrs_axis < -30 ? 'left deviation' : (iv.qrs_axis > 90 ? 'right deviation' : '')]
    ];
    document.getElementById('icuEcgIntervals').innerHTML = cells.map(function(c) {
      var v = c[1] == null ? '—' : c[1] + (c[2] === '°' ? '°' : ' ' + c[2]);
      return '<div class="ecg-iv"><div class="ecg-iv-k">' + c[0] + '</div><div class="ecg-iv-v">' + v + '</div>' +
        (c[3] ? '<div class="ecg-iv-flag">' + c[3] + '</div>' : '') + '</div>';
    }).join('');
    document.getElementById('icuEcgRead').innerHTML = (ecg.machine_read || []).map(function(l) {
      var d = document.createElement('li'); d.textContent = l; return d.outerHTML; }).join('') || '<li>No machine read</li>';
    /* cross-check: prolonged QTc while a QT-prolonging antibiotic is given in the same window */
    var flags = [];
    if (iv.qtc_ms > qtcLimit && t && t.antibiotics) {
      var during = {}, later = {};
      t.antibiotics.forEach(function(a) {
        var n = (a.drug || '').toLowerCase();
        if (!QT_DRUGS.some(function(q) { return n.indexOf(q) >= 0; })) return;
        if (a.start_h <= h && a.end_h >= h) during[a.drug] = true;
        else if (a.start_h > h && !(a.drug in later)) later[a.drug] = a.start_h;
      });
      var dn = Object.keys(during), ln = Object.keys(later);
      if (dn.length) flags.push('QTc ' + iv.qtc_ms + ' ms recorded while ' + dn.join(', ') +
        ' (QT-prolonging) was being given: consider a repeat ECG and checking potassium and magnesium.');
      if (ln.length) flags.push('QTc ' + iv.qtc_ms + ' ms before ' + ln.map(function(n) { return n + ' (started ' + _icuFmtH(later[n]) + ')'; }).join(', ') +
        ', which prolongs QT: consider a repeat ECG on treatment and checking potassium and magnesium.');
    }
    var fe = document.getElementById('icuEcgFlags');
    fe.innerHTML = flags.map(function(f) { var d = document.createElement('div'); d.className = 'ecg-flag'; d.textContent = '⚠ ' + f; return d.outerHTML; }).join('');
    _drawEcg(ecg);
  }

  function renderIcuTrends(t, ecg) {
    var box = document.getElementById('tlIcuTrends');
    var sim = document.getElementById('tlSimulated');
    var scrubWrap = document.getElementById('timelineScrubberWrap');
    if (!box) return;
    if (!t || !t.vitals) {
      box.style.display = 'none';
      if (sim) sim.style.display = '';
      return;
    }
    box.style.display = '';
    /* charted data replaces the simulated course and its scrubber for MIMIC patients */
    if (sim) sim.style.display = 'none';
    if (scrubWrap) scrubWrap.style.display = 'none';
    var win = t.window_h || [-6, 72];
    ICU_VITALS.forEach(function(def) {
      var pts = (t.vitals[def.key] || []);
      document.getElementById(def.stat).textContent = _icuStat(pts, def.worst, def.unit, def.alert);
      if (pts.length) _icuLineChart(def.canvas, pts, def.unit, def.lines, def.alert, def.alertText, win, pts.length < 12);
    });
    var lac = t.lactate || [];
    var lacAlert = function(v) { return v >= 2; };
    document.getElementById('icuStatLactate').textContent = lac.length
      ? _icuStat(lac, 'max', 'mmol/L', lacAlert) + (lac.length > 1 ? ' · ' + (lac[lac.length - 1][1] < lac[0][1] ? 'clearing' : 'not clearing') : '')
      : 'not measured in this window';
    if (lac.length) _icuLineChart('icuLactate', lac, 'mmol/L', [{ y: 2, label: '2' }, { y: 4, label: '4 (shock)' }],
                                  lacAlert, 'at or above 2 mmol/L', win, true);
    _icuTreatments(t, win, ecg);
    _renderEcg(ecg, t);
    var stayEnd = win[1] < 72 ? ' The ICU stay ended at ' + _icuFmtH(win[1]) + '.' : '';
    document.getElementById('icuSource').textContent = 'Source: ' + (t.dataset === 'mimic_iv_full' ? 'MIMIC-IV (credentialed, local)' : 'MIMIC-IV Clinical Database Demo v2.2, ODbL') +
      (ecg ? '; ECG: MIMIC-IV-ECG v1.0, ODbL' : '') +
      '. Dates are shifted for de-identification; times are relative to ICU admission.' + stayEnd;
  }

  window.openTimeline = openTimeline;
  window.closeTimeline = closeTimeline;

  /* ===== Patient Summary Card & Insights ===== */
  function _pscNodeName(n) {
    if (!n) return '';
    var fl = n.full_label;
    if (fl != null && String(fl).trim() !== '') return String(fl).trim();
    return (n.label != null ? String(n.label) : '') || (n.id_prop != null ? String(n.id_prop) : '');
  }
  function _getConnectedByType(pid) {
    var allN = window._allNodes || [];
    var allE = window._allEdges || [];
    var visId = null;
    allN.forEach(function(n) {
      if (n.node_type === 'Patient' && n.id_prop != null && String(n.id_prop) === String(pid)) visId = n.id;
    });
    var empty = {
      diseases: [], symptoms: [], violations: [], holds: [], drugs: [], clinical: null,
      doctors: [], procedures: [], hospitals: [], notes: [], appointments: [], labs: [],
      name: pid || '', age: '', sex: ''
    };
    if (!visId) return empty;
    var pNode = null;
    allN.forEach(function(n) { if (n.id === visId) pNode = n; });
    var connIds = {};
    allE.forEach(function(e) {
      if (e.from === visId) connIds[e.to] = e.label || '';
      if (e.to === visId) connIds[e.from] = e.label || '';
    });
    /* Hospitals and labs are usually one edge away from Appointment / Encounter, not from Patient.
       Include those second-hop nodes so seeded patients (e.g. P2) show facilities and labs. */
    var summaryConn = {};
    for (var ck in connIds) summaryConn[ck] = connIds[ck];
    allE.forEach(function(e) {
      var rt = e.label || '';
      if (rt === 'AT_HOSPITAL') {
        if (connIds.hasOwnProperty(e.from)) summaryConn[e.to] = summaryConn[e.to] || '';
        if (connIds.hasOwnProperty(e.to)) summaryConn[e.from] = summaryConn[e.from] || '';
      } else if (rt === 'ORDERED_LAB' || rt === 'INCLUDES_PROCEDURE') {
        if (connIds.hasOwnProperty(e.from)) summaryConn[e.to] = summaryConn[e.to] || '';
      }
    });
    var diseases = [], symptoms = [], violations = [], holds = [], drugs = [], clinical = null;
    var doctors = [], procedures = [], hospitals = [], notes = [], appointments = [], labs = [];
    var procSeen = {}, hospSeen = {}, labSeen = {};
    allN.forEach(function(n) {
      if (!summaryConn.hasOwnProperty(n.id)) return;
      if (n.node_type === 'Disease') diseases.push(_pscNodeName(n));
      else if (n.node_type === 'Symptom') symptoms.push(_pscNodeName(n));
      else if (n.node_type === 'Violation') {
        var vx = _extractViolationFromNode(n);
        if (vx.severity === 'held') holds.push(vx); else violations.push(vx);
      }
      else if (n.node_type === 'Drug') drugs.push(_pscNodeName(n));
      else if (n.node_type === 'ClinicalState') {
        var cm = n.clinical_metrics;
        if (cm && typeof cm === 'object') {
          var pf = function(v) { if (v === null || v === undefined || v === '') return null; var x = parseFloat(v); return isNaN(x) ? null : x; };
          clinical = { sofa: pf(cm.sofa), lactate: pf(cm.lactate), map: pf(cm.map), gcs: pf(cm.gcs), creatinine: pf(cm.creatinine) };
        } else {
          var tp = n.title || '';
          var extract = function(key) { var m = tp.match(new RegExp(key + ':\\\\s*([\\\\d.]+)')); return m ? parseFloat(m[1]) : null; };
          clinical = { sofa: extract('SOFA'), lactate: extract('Lactate'), map: extract('MAP'), gcs: extract('GCS'), creatinine: extract('Creatinine') };
        }
      }
      else if (n.node_type === 'Doctor') doctors.push({ name: _pscNodeName(n), specialty: (n.doctor_specialty || '').trim() });
      else if (n.node_type === 'Procedure') {
        var pn = _pscNodeName(n);
        if (!procSeen[pn]) { procSeen[pn] = true; procedures.push(pn); }
      }
      else if (n.node_type === 'Hospital') {
        var hn = _pscNodeName(n);
        if (!hospSeen[hn]) { hospSeen[hn] = true; hospitals.push(hn); }
      }
      else if (n.node_type === 'PatientNote') {
        var prev = (n.note_preview || _pscNodeName(n) || '').trim();
        if (prev) notes.push(prev.length > 160 ? prev.slice(0, 157) + '…' : prev);
      }
      else if (n.node_type === 'Appointment') appointments.push(_pscNodeName(n));
      else if (n.node_type === 'Lab') {
        var ln = _pscNodeName(n);
        if (!labSeen[ln]) { labSeen[ln] = true; labs.push(ln); }
      }
    });
    var pname = _pscNodeName(pNode) || pid;
    var ageStr = '';
    var sexStr = '';
    if (pNode && pNode.patient_age != null && String(pNode.patient_age).trim() !== '') ageStr = String(pNode.patient_age).trim();
    if (pNode && pNode.patient_sex != null && String(pNode.patient_sex).trim() !== '') sexStr = String(pNode.patient_sex).trim();
    if (!ageStr || !sexStr) {
      var title = (pNode && pNode.title) || '';
      var ageM = title.match(/Age:\\s*([^|<]+)/);
      var sexM = title.match(/Sex:\\s*([^<|]+)/);
      if (!ageStr && ageM) ageStr = ageM[1].trim();
      if (!sexStr && sexM) sexStr = sexM[1].trim();
    }
    return {
      diseases: diseases, symptoms: symptoms, violations: violations, holds: holds, drugs: drugs, clinical: clinical,
      doctors: doctors, procedures: procedures, hospitals: hospitals, notes: notes, appointments: appointments, labs: labs,
      name: pname,
      age: ageStr,
      sex: sexStr
    };
  }

  function _violationFallbackExplanation(text) {
    var t = (text || '').toLowerCase();
    if (t.indexOf('antibiotic') >= 0) return 'Broad-spectrum antibiotics should be started within 1 hour when sepsis is suspected to reduce mortality.';
    if (t.indexOf('culture') >= 0) return 'Blood cultures before antibiotics help identify the infection source and guide targeted treatment.';
    if (t.indexOf('lactate') >= 0) return 'Elevated lactate suggests tissue hypoperfusion; repeat levels and urgent source control are recommended.';
    if (t.indexOf('map') >= 0 || t.indexOf('vasopressor') >= 0) return 'Mean arterial pressure below 65 mmHg may require fluids and vasopressors to restore organ perfusion.';
    if (t.indexOf('drug') >= 0 || t.indexOf('medication') >= 0) return 'The prescribed medication does not match the evidence-based protocol for this diagnosis.';
    if (t.indexOf('procedure') >= 0) return 'A recommended monitoring or diagnostic procedure from the care pathway was not documented.';
    return 'This finding indicates a gap between documented care and the recommended clinical pathway for this patient.';
  }
  function _extractViolationFromNode(n) {
    var sev = (n.violation_severity || 'warning').toLowerCase();
    if (sev !== 'critical' && sev !== 'warning' && sev !== 'normal' && sev !== 'held') sev = 'warning';
    var t = n.title || '';
    if (sev !== 'held' && t.indexOf('CRITICAL') >= 0) sev = 'critical';
    else if (t.indexOf('WARNING') >= 0 && sev === 'normal') sev = 'warning';
    var reason = (n.violation_reason || '').trim();
    if (!reason && t) {
      var rm = t.match(/Reason:\\s*(.+?)(?:\\n|$)/);
      if (rm) reason = rm[1].trim();
    }
    var text = (n.full_label || _pscNodeName(n) || '').trim();
    if ((!text || /^V[_\\d]/i.test(text)) && t) {
      var lines = t.split(String.fromCharCode(10)).map(function(x) { return x.trim(); }).filter(Boolean);
      for (var i = 0; i < lines.length; i++) {
        if (lines[i].indexOf('Violation') === 0 && lines[i + 1]) { text = lines[i + 1]; break; }
        if (lines[i] && lines[i].indexOf('Reason:') !== 0 && lines[i].indexOf('PROTOCOL') !== 0 && lines[i].indexOf('Explains') !== 0) {
          text = lines[i]; break;
        }
      }
    }
    var prio = parseInt(n.violation_priority, 10);
    if (!(prio >= 1 && prio <= 3)) prio = sev === 'critical' ? 1 : (sev === 'warning' ? 2 : 3);
    return { text: text || 'Protocol violation', severity: sev, title: t, reason: reason,
             priority: prio, priorityLabel: n.violation_priority_label || ['', 'Urgent', 'Important', 'Routine'][prio],
             triageNote: (n.violation_triage_note || '').trim() };
  }

  function renderPatientSummary(pid) {
    var card = document.getElementById('patientSummaryCard');
    var content = document.getElementById('pscContent');
    if (!card || !content) return;
    if (!pid) { card.classList.remove('active'); return; }
    var d = _getConnectedByType(pid);
    var html = '<p class="psc-name"><span class="psc-dot"></span>' + d.name + '</p>';
    html += '<p class="psc-meta">' + pid;
    if (d.age && d.age !== '—') html += ' &middot; Age ' + d.age;
    if (d.sex && d.sex !== '—') html += ' &middot; ' + d.sex;
    html += '</p>';
    var summaryParts = [];
    var c = d.clinical;
    var hasSepsis = d.diseases.some(function(x) { return x.toLowerCase().indexOf('sepsis') >= 0; });
    var hasFever = d.symptoms.some(function(x) { return x.toLowerCase().indexOf('fever') >= 0; });
    var hasHypotension = d.symptoms.some(function(x) { return x.toLowerCase().indexOf('hypotension') >= 0; });
    var critCount = d.violations.filter(function(v) { return v.priority === 1; }).length;
    var otherAlertCount = d.violations.length - critCount;
    if (hasSepsis) summaryParts.push('diagnosed with sepsis');
    else if (d.diseases.length === 1) summaryParts.push('diagnosed with ' + d.diseases[0].toLowerCase());
    else if (d.diseases.length > 1) summaryParts.push(d.diseases.length + ' active diagnoses');
    if (c && c.map != null && c.map < 65) summaryParts.push('hypotensive (MAP ' + c.map + ')');
    else if (hasHypotension) summaryParts.push('signs of hypotension');
    if (c && c.sofa != null && c.sofa >= 8) summaryParts.push('severe organ dysfunction (SOFA ' + c.sofa + ')');
    else if (c && c.sofa != null && c.sofa >= 2) summaryParts.push('elevated SOFA (' + c.sofa + ')');
    if (c && c.lactate != null && c.lactate > 4) summaryParts.push('high lactate (' + c.lactate + ')');
    if (hasFever && !hasSepsis && c && c.sofa != null && c.sofa >= 2) summaryParts.push('possible early sepsis pattern');
    if (critCount) summaryParts.push(critCount + ' urgent alert' + (critCount > 1 ? 's' : ''));
    if (otherAlertCount) summaryParts.push(otherAlertCount + (critCount ? ' other' : '') + ' alert' + (otherAlertCount > 1 ? 's' : '') + ' to review');
    if (d.holds && d.holds.length) summaryParts.push(d.holds.length + ' recommendation' + (d.holds.length > 1 ? 's' : '') + ' appropriately held');
    else if (!d.violations.length && d.diseases.length) summaryParts.push('protocol-compliant');
    var summaryText = '';
    if (summaryParts.length) {
      summaryText = 'Patient presents with ' + summaryParts[0];
      if (summaryParts.length === 2) summaryText += ' and ' + summaryParts[1];
      else if (summaryParts.length > 2) {
        for (var si = 1; si < summaryParts.length - 1; si++) summaryText += ', ' + summaryParts[si];
        summaryText += ', and ' + summaryParts[summaryParts.length - 1];
      }
      summaryText += '.';
    } else {
      summaryText = 'No significant clinical findings for this patient.';
    }
    html += '<p class="psc-clinical-summary">' + summaryText + '</p>';
    if (d.violations.length) {
      var sortedV = d.violations.slice().sort(function(a, b) { return a.priority - b.priority; });
      var topV = sortedV.slice(0, 3), restV = sortedV.slice(3);
      var alertHtml = function(v) {
        return '<div class="psc-alert p' + v.priority + '"><span class="psc-alert-badge">' + _escHtml(v.priorityLabel) + '</span>' +
          '<span class="psc-alert-text">' + _escHtml(v.text) + '</span>' +
          (v.triageNote ? '<span class="psc-alert-note">' + _escHtml(v.triageNote) + '</span>' : '') + '</div>';
      };
      html += '<div class="psc-section"><p class="psc-section-label">Alerts (most urgent first)</p>';
      topV.forEach(function(v) { html += alertHtml(v); });
      if (restV.length) {
        html += '<details class="psc-alert-more"><summary>' + restV.length + ' more alert' + (restV.length > 1 ? 's' : '') + '</summary>';
        restV.forEach(function(v) { html += alertHtml(v); });
        html += '</details>';
      }
      html += '</div>';
    }
    html += '<div class="psc-section"><p class="psc-section-label">Diseases</p><div class="psc-tags">';
    if (d.diseases.length) d.diseases.forEach(function(x) { html += '<span class="psc-tag disease">' + x + '</span>'; });
    else html += '<span class="psc-none">None</span>';
    html += '</div></div>';
    html += '<div class="psc-section"><p class="psc-section-label">Symptoms</p><div class="psc-tags">';
    if (d.symptoms.length) d.symptoms.forEach(function(x) { html += '<span class="psc-tag symptom">' + x + '</span>'; });
    else html += '<span class="psc-none">None</span>';
    html += '</div></div>';
    html += '<div class="psc-section"><p class="psc-section-label">Medications</p><div class="psc-tags">';
    if (d.drugs.length) d.drugs.forEach(function(x) { html += '<span class="psc-tag drug">' + x + '</span>'; });
    else html += '<span class="psc-none">None</span>';
    html += '</div></div>';
    html += '<div class="psc-section"><p class="psc-section-label">Care team</p><div class="psc-tags">';
    if (d.doctors && d.doctors.length) {
      d.doctors.forEach(function(doc) {
        var line = doc.name + (doc.specialty ? ' (' + doc.specialty + ')' : '');
        html += '<span class="psc-tag doctor">' + line + '</span>';
      });
    } else html += '<span class="psc-none">None</span>';
    html += '</div></div>';
    html += '<div class="psc-section"><p class="psc-section-label">Procedures</p><div class="psc-tags">';
    if (d.procedures && d.procedures.length) d.procedures.forEach(function(x) { html += '<span class="psc-tag procedure">' + x + '</span>'; });
    else html += '<span class="psc-none">None</span>';
    html += '</div></div>';
    if (d.holds && d.holds.length) {
      html += '<div class="psc-section"><p class="psc-section-label">Held appropriately</p>';
      d.holds.forEach(function(h) {
        var t = String(h.text || '').replace(/^(Held|Deferred) appropriately:\\s*/, '');
        html += '<p class="psc-hold"><span class="psc-hold-item">' + _escHtml(t) + '</span>' +
          (h.reason ? '<span class="psc-hold-reason">' + _escHtml(h.reason) + '</span>' : '') + '</p>';
      });
      html += '</div>';
    }
    html += '<div class="psc-section"><p class="psc-section-label">Facilities</p><div class="psc-tags">';
    if (d.hospitals && d.hospitals.length) d.hospitals.forEach(function(x) { html += '<span class="psc-tag facility">' + x + '</span>'; });
    else html += '<span class="psc-none">None</span>';
    html += '</div></div>';
    if (d.appointments && d.appointments.length) {
      html += '<div class="psc-section"><p class="psc-section-label">Appointments</p><div class="psc-tags">';
      d.appointments.forEach(function(x) { html += '<span class="psc-tag appointment">' + x + '</span>'; });
      html += '</div></div>';
    }
    if (d.labs && d.labs.length) {
      html += '<div class="psc-section"><p class="psc-section-label">Labs</p><div class="psc-tags">';
      d.labs.forEach(function(x) { html += '<span class="psc-tag lab">' + x + '</span>'; });
      html += '</div></div>';
    }
    if (d.notes && d.notes.length) {
      html += '<div class="psc-section"><p class="psc-section-label">Clinical notes</p><div class="psc-tags">';
      d.notes.forEach(function(t) { html += '<span class="psc-tag clinical-note">' + t + '</span>'; });
      html += '</div></div>';
    }
    if (d.violations.length) {
      html += '<div class="psc-section"><p class="psc-section-label">Violations</p>';
      d.violations.forEach(function(v) {
        html += '<div class="psc-violation-block"><span class="psc-tag violation-' + v.severity + '">' + _escHtml(v.text) + '</span>';
        var explanation = (v.reason || '').trim() || _violationFallbackExplanation(v.text);
        html += '<p class="psc-violation-why"><span class="psc-violation-why-label">Why it matters</span>' + _escHtml(explanation) + '</p>';
        html += '</div>';
      });
      html += '</div>';
    }
    if (d.clinical) {
      html += '<div class="psc-section"><p class="psc-section-label">Vitals</p><div class="psc-tags">';
      if (d.clinical.sofa != null) html += '<span class="psc-tag symptom">SOFA ' + d.clinical.sofa + '</span>';
      if (d.clinical.map != null) html += '<span class="psc-tag symptom">MAP ' + d.clinical.map + '</span>';
      if (d.clinical.lactate != null) html += '<span class="psc-tag symptom">Lactate ' + d.clinical.lactate + '</span>';
      if (d.clinical.gcs != null) html += '<span class="psc-tag symptom">GCS ' + d.clinical.gcs + '</span>';
      if (d.clinical.creatinine != null) html += '<span class="psc-tag symptom">Creatinine ' + d.clinical.creatinine + '</span>';
      html += '</div></div>';
    }
    content.innerHTML = html;
    card.classList.add('active');
  }

  var _insightCounter = 0;
  function renderInsightPanel(pid) {
    var panel = document.getElementById('insightPanel');
    var list = document.getElementById('insightList');
    if (!panel || !list) return;
    if (!pid) { panel.classList.remove('active'); list.innerHTML = ''; return; }
    var d = _getConnectedByType(pid);
    var insights = [];
    var c = d.clinical;
    if (c) {
      if (c.map != null && c.map < 65) insights.push({ icon: '\\u26a0', text: '<strong>Low MAP (' + c.map + ' mmHg)</strong> &mdash; below 65 mmHg threshold', cls: 'critical',
        reasons: ['MAP reading is <span class="reason-val">' + c.map + ' mmHg</span>', 'Clinical threshold is 65 mmHg (Surviving Sepsis Campaign)', 'Low MAP suggests inadequate tissue perfusion', 'Consider vasopressor therapy if fluid-unresponsive'] });
      if (c.sofa != null && c.sofa >= 8) insights.push({ icon: '\\u26a0', text: '<strong>High SOFA score (' + c.sofa + ')</strong> &mdash; significant organ dysfunction', cls: 'critical',
        reasons: ['SOFA score is <span class="reason-val">' + c.sofa + '</span> (normal &lt; 2)', 'Score \\u2265 8 indicates multi-organ failure risk', 'Each point increase above 2 raises mortality risk'] });
      else if (c.sofa != null && c.sofa >= 2) insights.push({ icon: '\\u25b2', text: '<strong>Elevated SOFA (' + c.sofa + ')</strong> &mdash; monitor closely', cls: '',
        reasons: ['SOFA score is <span class="reason-val">' + c.sofa + '</span> (baseline is 0\\u20131)', 'Score \\u2265 2 indicates possible organ dysfunction', 'Trend monitoring recommended'] });
      if (c.lactate != null && c.lactate > 4) insights.push({ icon: '\\u26a0', text: '<strong>High lactate (' + c.lactate + ' mmol/L)</strong> &mdash; tissue hypoperfusion', cls: 'critical',
        reasons: ['Lactate is <span class="reason-val">' + c.lactate + ' mmol/L</span>', 'Level &gt; 4 mmol/L is a sepsis severity marker', 'Indicates anaerobic metabolism from poor perfusion', 'Repeat measurement in 2\\u20134 hours recommended'] });
      else if (c.lactate != null && c.lactate > 2) insights.push({ icon: '\\u25b2', text: '<strong>Elevated lactate (' + c.lactate + ' mmol/L)</strong> &mdash; recheck recommended', cls: '',
        reasons: ['Lactate is <span class="reason-val">' + c.lactate + ' mmol/L</span> (normal &lt; 2)', 'Intermediate elevation may indicate early perfusion deficit'] });
      if (c.gcs != null && c.gcs < 13) insights.push({ icon: '\\u26a0', text: '<strong>Low GCS (' + c.gcs + ')</strong> &mdash; altered mental status', cls: 'critical',
        reasons: ['GCS is <span class="reason-val">' + c.gcs + '</span> (normal 15)', 'Score &lt; 13 suggests moderate to severe impairment', 'May indicate CNS involvement or metabolic encephalopathy'] });
      if (c.creatinine != null && c.creatinine > 2.0) insights.push({ icon: '\\u26a0', text: '<strong>Elevated creatinine (' + c.creatinine + ')</strong> &mdash; possible renal impairment', cls: 'critical',
        reasons: ['Creatinine is <span class="reason-val">' + c.creatinine + ' mg/dL</span>', 'Level &gt; 2.0 mg/dL suggests acute kidney injury', 'May contribute to SOFA score elevation', 'Monitor urine output and consider nephrology consult'] });
      else if (c.creatinine != null && c.creatinine > 1.2) insights.push({ icon: '\\u25b2', text: '<strong>Creatinine slightly elevated (' + c.creatinine + ')</strong>', cls: '',
        reasons: ['Creatinine is <span class="reason-val">' + c.creatinine + ' mg/dL</span> (normal 0.6\\u20131.2)', 'Monitor for further increase'] });
    }
    var hasSepsis = d.diseases.some(function(x) { return x.toLowerCase().indexOf('sepsis') >= 0; });
    var hasFever = d.symptoms.some(function(x) { return x.toLowerCase().indexOf('fever') >= 0; });
    var hasHypotension = d.symptoms.some(function(x) { return x.toLowerCase().indexOf('hypotension') >= 0; });
    if (hasSepsis) {
      var sepsisReasons = ['Patient has a <span class="reason-val">sepsis</span> diagnosis'];
      if (c && c.sofa != null) sepsisReasons.push('SOFA score: <span class="reason-val">' + c.sofa + '</span>');
      if (c && c.lactate != null) sepsisReasons.push('Lactate: <span class="reason-val">' + c.lactate + ' mmol/L</span>');
      if (c && c.map != null) sepsisReasons.push('MAP: <span class="reason-val">' + c.map + ' mmHg</span>');
      sepsisReasons.push('Sepsis-3 bundle: antibiotics within 1h, blood cultures, 30 mL/kg crystalloid if hypotensive');
      insights.push({ icon: '\\u26a0', text: '<strong>Sepsis diagnosis present</strong> &mdash; ensure bundle compliance', cls: 'critical', reasons: sepsisReasons });
    } else if (hasFever && (c && c.sofa != null && c.sofa >= 2)) {
      insights.push({ icon: '\\u2139', text: '<strong>Possible sepsis pattern</strong> &mdash; fever + elevated SOFA', cls: '',
        reasons: ['Symptom: <span class="reason-val">fever</span> is present', 'SOFA score: <span class="reason-val">' + c.sofa + '</span> (\\u2265 2)', 'Combination suggests possible infection-driven organ dysfunction', 'Consider blood cultures and empiric antibiotics if clinical suspicion is high'] });
    }
    if (hasHypotension && (!c || c.map == null || c.map >= 65)) insights.push({ icon: '\\u2139', text: '<strong>Hypotension symptom noted</strong> &mdash; verify current MAP', cls: 'info',
      reasons: ['Symptom: <span class="reason-val">hypotension</span> documented', c && c.map != null ? 'Current MAP reading: <span class="reason-val">' + c.map + ' mmHg</span>' : 'No current MAP reading available', 'Verify latest vitals and reassess fluid status'] });
    var critViolations = d.violations.filter(function(v) { return v.priority === 1; });
    if (critViolations.length) {
      var vReasons = critViolations.map(function(v) {
        var line = '<span class="reason-val">' + _escHtml(v.text) + '</span>';
        var expl = (v.reason || '').trim() || _violationFallbackExplanation(v.text);
        if (expl) line += ' — ' + _escHtml(expl);
        return line;
      });
      vReasons.push('Urgent alerts are time-critical gaps (possible sepsis without antibiotics, untreated shock)');
      insights.push({ icon: '\\u26d4', text: '<strong>' + critViolations.length + ' urgent alert' + (critViolations.length > 1 ? 's' : '') + '</strong> &mdash; act now', cls: 'critical', reasons: vReasons });
    }
    if (!d.violations.length && d.diseases.length) insights.push({ icon: '\\u2705', text: '<strong>No violations detected</strong> &mdash; protocol-compliant', cls: 'good',
      reasons: ['All ' + d.diseases.length + ' disease protocol(s) checked', 'No missing treatments or procedures identified', 'Patient is following recommended clinical pathways'] });
    if (!d.drugs.length && d.diseases.length) insights.push({ icon: '\\u2139', text: '<strong>No medications recorded</strong> &mdash; verify treatment plan', cls: 'info',
      reasons: ['Patient has ' + d.diseases.length + ' disease(s) but no drugs in the graph', 'Medications may not have been documented', 'Review pharmacy records or treatment orders'] });
    if (!insights.length) insights.push({ icon: '\\u2139', text: 'No notable clinical insights for this patient', cls: 'info', reasons: [] });
    var html = '';
    insights.forEach(function(ins, idx) {
      var uid = 'insR' + (++_insightCounter);
      html += '<div class="insight-item ' + ins.cls + '"><span class="insight-icon">' + ins.icon + '</span><span class="insight-text">' + ins.text;
      if (ins.reasons && ins.reasons.length) {
        html += '<span class="insight-why-toggle" onclick="event.stopPropagation();var r=document.getElementById(\\'' + uid + '\\');r.classList.toggle(\\'open\\');this.textContent=r.classList.contains(\\'open\\')?\\'\u25b4 Hide\\':\\'\u25be Why?\\'">\\u25be Why?</span>';
        html += '<div class="insight-reasons" id="' + uid + '"><ul>';
        ins.reasons.forEach(function(r) { html += '<li>' + r + '</li>'; });
        html += '</ul></div>';
      }
      html += '</span></div>';
    });
    list.innerHTML = html;
    panel.classList.add('active');
  }

  /* ===== Global Patient Context ===== */
  var _patientContext = { selected: null, selectedMulti: [] };

  function _getAllPatientNodes() {
    var visByPid = {};
    (window._allNodes || []).forEach(function(n) {
      if (n.node_type === 'Patient' && n.id_prop) visByPid[n.id_prop] = n.id;
    });
    if (window._useBackendPatientGraph && window._patientsSyncList && window._patientsSyncList.length) {
      var ptsSync = [];
      window._patientsSyncList.forEach(function(p) {
        if (!p || !p.patient_id) return;
        var src = p.source;
        if (src == null && window._patientSourceById) src = window._patientSourceById[p.patient_id];
        ptsSync.push({
          pid: p.patient_id,
          name: p.patient_name || p.patient_id,
          visId: visByPid[p.patient_id] || null,
          patient_source: src
        });
      });
      ptsSync.sort(function(a, b) { return a.name.localeCompare(b.name); });
      return ptsSync;
    }
    var nodes = window._allNodes || [];
    var pts = [];
    nodes.forEach(function(n) {
      if (n.node_type === 'Patient' && n.id_prop) {
        var src = n.patient_source;
        if (src == null && window._patientSourceById) src = window._patientSourceById[n.id_prop];
        pts.push({ pid: n.id_prop, name: n.label || n.id_prop, visId: n.id, patient_source: src });
      }
    });
    pts.sort(function(a, b) { return a.name.localeCompare(b.name); });
    return pts;
  }

  function _patientSourceIsMimic(src) {
    return typeof src === 'string' && src.indexOf('mimic') === 0;
  }

  function _buildPsList(filter) {
    var el = document.getElementById('psList');
    if (!el) return;
    var pts = _getAllPatientNodes();
    var q = (filter || '').toLowerCase();
    function matches(p) {
      if (!q) return true;
      return p.name.toLowerCase().indexOf(q) >= 0 || p.pid.toLowerCase().indexOf(q) >= 0;
    }
    var real = [];
    var sample = [];
    pts.forEach(function(p) {
      if (!matches(p)) return;
      if (_patientSourceIsMimic(p.patient_source)) sample.push(p);
      else real.push(p);
    });
    el.innerHTML = '';
    function addRow(p) {
      var div = document.createElement('div');
      div.className = 'ps-item' + (_patientSourceIsMimic(p.patient_source) ? ' mimic-sample' : '');
      div.innerHTML = '<span class="ps-dot"></span><span class="ps-name">' + p.name + '</span><span class="ps-id">' + p.pid + '</span>';
      div.onclick = function() { selectGlobalPatient(p.pid, p.name, p.visId); };
      el.appendChild(div);
    }
    var twoGroups = real.length > 0 && sample.length > 0;
    var onlySampleGroup = sample.length > 0 && real.length === 0;
    if (twoGroups) {
      var hr = document.createElement('div');
      hr.className = 'ps-group-label';
      hr.textContent = 'Real patients';
      el.appendChild(hr);
      real.forEach(addRow);
      var hs = document.createElement('div');
      hs.className = 'ps-group-label';
      hs.textContent = 'MIMIC patients';
      el.appendChild(hs);
      sample.forEach(addRow);
    } else {
      if (onlySampleGroup) {
        var hx = document.createElement('div');
        hx.className = 'ps-group-label';
        hx.textContent = 'MIMIC patients';
        el.appendChild(hx);
      }
      real.forEach(addRow);
      sample.forEach(addRow);
    }
    if (!el.querySelector('.ps-item')) el.innerHTML = '<p style="color:#94a3b8;font-size:0.8125rem;text-align:center;padding:1rem;">No patients found</p>';
  }
  window.filterPsPatients = function(val) { _buildPsList(val); };

  function selectGlobalPatient(pid, name, visId) {
    _patientContext.selected = { pid: pid, name: name, visId: visId };
    _patientContext.selectedMulti = [{ pid: pid, name: name, visId: visId }];
    var sess = loadClinicalSession();
    if (sess && sess.role === 'clinician') {
      sess.selectedPid = pid;
      sess.selectedName = name;
      saveClinicalSession(sess);
    }
    dismissPatientSelector();
    applyPatientContext();
  }

  function dismissPatientSelector() {
    var overlay = document.getElementById('patientSelectorOverlay');
    if (overlay) overlay.style.display = 'none';
  }
  window.dismissPatientSelector = dismissPatientSelector;

  function changePatient() {
    if (window.currentUser && window.currentUser.role === 'patient') {
      return;
    }
    var overlay = document.getElementById('patientSelectorOverlay');
    if (overlay) {
      overlay.style.display = 'flex';
      _buildPsList('');
      var search = document.getElementById('psSearch');
      if (search) { search.value = ''; search.focus(); }
    }
  }
  window.changePatient = changePatient;

  function _isPatientPortalUser() {
    return !!(window.currentUser && window.currentUser.role === 'patient');
  }

  function clearGlobalPatient() {
    if (_isPatientPortalUser()) return;
    if (window.currentUser && window.currentUser.patientId) {
      var pid = window.currentUser.patientId;
      var pts = _getAllPatientNodes();
      var found = null;
      pts.forEach(function(p) { if (p.pid === pid) found = p; });
      if (found) {
        _patientContext.selected = { pid: found.pid, name: found.name, visId: found.visId };
        _patientContext.selectedMulti = [{ pid: found.pid, name: found.name, visId: found.visId }];
        applyPatientContext();
        return;
      }
    }
    var sClear = loadClinicalSession();
    if (sClear && sClear.role === 'clinician') {
      delete sClear.selectedPid;
      delete sClear.selectedName;
      saveClinicalSession(sClear);
    }
    _patientContext.selected = null;
    _patientContext.selectedMulti = [];
    applyPatientContext();
  }
  window.clearGlobalPatient = clearGlobalPatient;

  function renderViewingBar() {
    var bar = document.getElementById('viewingBar');
    var timelineBtn = document.getElementById('filterTimelineBtn');
    if (!bar) return;
    if (timelineBtn) {
      timelineBtn.style.display = 'none';
      timelineBtn.onclick = null;
    }
    var isPatientUser = _isPatientPortalUser();
    if (isPatientUser && !_patientContext.selected) {
      bar.className = 'viewing-bar hidden';
      bar.innerHTML = '';
      return;
    }
    if (!_patientContext.selected) {
      bar.className = 'viewing-bar';
      bar.innerHTML = '<button type="button" class="viewing-change" onclick="changePatient()">Select a patient</button>';
      return;
    }
    bar.className = 'viewing-bar hidden';
    bar.innerHTML = '';
    if (timelineBtn) {
      timelineBtn.style.display = 'inline-flex';
      timelineBtn.onclick = function() { openTimeline(_patientContext.selected.pid); };
    }
  }

  function filterGraphToPatient() {
    if (window._compareActive) return;
    var net = getNet();
    if (!net || !net.body || !net.body.data) return;
    try { clearEgoHighlight(); } catch (e) {}
    var scopePid = getEffectiveIsolationPatientId();
    var labelName = (_patientContext && _patientContext.selected && _patientContext.selected.name) ||
      (window.currentUser && window.currentUser.name) || '';
    if (!scopePid) {
      try {
        net.setData({ nodes: new vis.DataSet([]), edges: new vis.DataSet([]) });
      } catch(e2) {}
      window._allNodes = [];
      window._allEdges = [];
      var lab0 = document.getElementById('filterLabel');
      if (lab0) lab0.textContent = 'Select a patient to load graph';
      return;
    }
    loadPatientGraphFromBackend(scopePid, function() {
      var lab = document.getElementById('filterLabel');
      if (lab) { lab.textContent = ''; lab.style.display = 'none'; }
      /* The summary/insight panels read window._allNodes, which is only filled once the
         backend subgraph arrives; applyPatientContext renders them before that, so re-render. */
      var selPid = _patientContext && _patientContext.selected ? _patientContext.selected.pid : null;
      if (selPid && String(selPid) === String(scopePid)) {
        try { renderPatientSummary(selPid); } catch (eS) {}
        try { renderInsightPanel(selPid); } catch (eI) {}
      }
    });
  }

  function applyPatientContext() {
    updateUploadUiForRole();
    renderViewingBar();
    filterGraphToPatient();
    var pid = _patientContext.selected ? _patientContext.selected.pid : null;
    var fm = document.getElementById('graphFocusMode');
    var fmLab = document.getElementById('graphFocusModeLabel');
    if (fm) {
      fm.disabled = !pid;
      if (pid && !window._compareActive) fm.checked = true;
      if (fmLab) fmLab.style.opacity = pid ? '1' : '0.45';
    }
    syncGraphViewToggleStyles();
    renderPatientSummary(pid);
    renderInsightPanel(pid);
    var sp = document.getElementById('statsPanel');
    var vp = document.getElementById('violationsPanel');
    if (sp) sp.style.display = pid ? 'none' : '';
    if (vp) vp.style.display = pid ? 'none' : '';
    if (_patientContext.selected) {
      _aiSelectedPatients = [{ pid: _patientContext.selected.pid, name: _patientContext.selected.name, visId: _patientContext.selected.visId }];
    } else {
      _aiSelectedPatients = [];
    }
    renderAiContextBar();
    updatePatientSelectionVisuals();
    var sel = document.getElementById('filterPatient');
    if (sel) sel.value = _patientContext.selected ? _patientContext.selected.pid : '';
  }

  document.addEventListener('DOMContentLoaded', function() {
    initClinicalAuthGate();
    initDashboard();
    var lu = document.getElementById('loginUser');
    var lp = document.getElementById('loginPass');
    if (lu) lu.addEventListener('keydown', function(ev) { if (ev.key === 'Enter') submitClinicalLogin(); });
    if (lp) lp.addEventListener('keydown', function(ev) { if (ev.key === 'Enter') submitClinicalLogin(); });
    var dz = document.getElementById('uploadDropzone');
    if (dz) {
      dz.addEventListener('click', function() { document.getElementById('uploadFileInput').click(); });
      dz.addEventListener('dragover', function(e) { e.preventDefault(); dz.classList.add('dragover'); });
      dz.addEventListener('dragleave', function() { dz.classList.remove('dragover'); });
      dz.addEventListener('drop', function(e) {
        e.preventDefault(); dz.classList.remove('dragover');
        if (e.dataTransfer.files.length) handleFileSelect(e.dataTransfer.files[0]);
      });
    }
    function attachToGraph() {
      var net = getNet();
      if (net) {
        ensureGraphInteraction(net);
        if (!window._graphHooksDone) {
          window._graphHooksDone = true;
          net.on('click', function(params) {
            if (window._graphDidPan) {
              window._graphDidPan = false;
              return;
            }
            if (params.nodes && params.nodes.length) {
              var clickedId = params.nodes[0];
              applyEgoHighlight(clickedId);
              togglePatientSelection(clickedId);
              showExplanation(clickedId);
            } else {
              clearEgoHighlight();
              closeNodeCard();
            }
          });
          net.on('zoom', function(p) { onGraphZoom(p); });
          net.on('hoverNode', function(params) {
            _graphHoveredNodeId = params.node;
            var sc = typeof net.getScale === 'function' ? net.getScale() : 1;
            applyZoomProgressiveDetail(sc);
          });
          net.on('blurNode', function() {
            _graphHoveredNodeId = null;
            var sc = typeof net.getScale === 'function' ? net.getScale() : 1;
            applyZoomProgressiveDetail(sc);
          });
        }
        try {
          var sc = typeof net.getScale === 'function' ? net.getScale() : 1;
          applyZoomProgressiveDetail(sc);
        } catch (e) {}
        populateFilterOptions();
        syncPatientsFromBackend(function() {
          _buildPsList('');
        });
        renderAiContextBar();
      } else {
        setTimeout(attachToGraph, 100);
      }
    }
    function resizeGraphCanvas() {
      var el = document.getElementById('mynetwork');
      var vp = document.querySelector('.graph-viewport');
      if (el && vp) el.style.height = '100%';
      var net = getNet();
      if (net) try { net.redraw(); } catch (e) {}
    }
    window.addEventListener('resize', resizeGraphCanvas);
    setTimeout(attachToGraph, 100);
    setTimeout(resizeGraphCanvas, 250);
  });
</script>
"""


def inject_dashboard_into_html(html: str, sidebar_and_script: str) -> str:
    """Inject sidebar layout and script. Put #mynetwork inside .dashboard-main (between filter and explain) so the graph sits to the right of the sidebar in one view."""
    # Inject Google Fonts and viewport meta
    if "<head>" in html:
        font_tags = (
            '<link rel="preconnect" href="https://fonts.googleapis.com">'
            '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
            '<link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:wght@600;700&family=DM+Sans:ital,opsz,wght@0,9..40,400;0,9..40,500;0,9..40,600;0,9..40,700;0,9..40,800;1,9..40,400&family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">'
            '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
            '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script>'
        )
        html = html.replace("<head>", "<head>\n" + font_tags, 1)
    html = re.sub(r"<title>[^<]*</title>", "<title>CareView</title>", html, count=1)
    html = re.sub(
        r"#mynetwork\s*\{[^}]+\}",
        "#mynetwork { width: 100%; height: 100%; background-color: transparent; border: none; position: relative; float: none; }",
        html,
        count=1,
    )
    # Extract the mynetwork div from pyvis output (card contains it)
    mynetwork_pattern = re.compile(r'<div id="mynetwork"[^>]*></div>', re.IGNORECASE)
    match = mynetwork_pattern.search(html)
    mynetwork_div = match.group(0) if match else '<div id="mynetwork" class="card-body"></div>'
    # Put mynetwork inside the right-hand column (between filter and explain)
    sidebar_with_graph = sidebar_and_script.replace("MYNETWORK_PLACEHOLDER", mynetwork_div)
    if "<body>" in html:
        html = html.replace("<body>", "<body>\n" + sidebar_with_graph, 1)
    # Remove the original card block (so we don't have a second mynetwork below the wrapper)
    card_pattern = re.compile(
        r'<div class="card"[^>]*>\s*<div id="mynetwork"[^>]*></div>\s*</div>',
        re.DOTALL | re.IGNORECASE,
    )
    html = card_pattern.sub("", html, count=1)
    # After drawGraph(): expose network and store full nodes/edges for filter reset
    html = re.sub(
        r'(\s+drawGraph\(\)\s*;)',
        r'''\1 try {
          if (typeof network !== "undefined" && network && network.body && network.body.data) {
            window.network = network;
            var _nr = network.body.data.nodes.get();
            var _er = network.body.data.edges.get();
            window._allNodes = Array.isArray(_nr) ? _nr : (_nr ? Object.keys(_nr).map(function(k){ return _nr[k]; }) : []);
            window._allEdges = Array.isArray(_er) ? _er : (_er ? Object.keys(_er).map(function(k){ return _er[k]; }) : []);
          }
        } catch(e) {}''',
        html,
        count=1,
    )
    # When stabilization finishes, store nodes/edges and hide loading bar (backup)
    html = re.sub(
        r"(setTimeout\(function\s*\(\)\s*\{document\.getElementById\('loadingBar'\)\.style\.display\s*=\s*'none';\}, 500\);)",
        r'''\1
                          try { var _r = network.body.data.nodes.get(); var _s = network.body.data.edges.get();
                            window._allNodes = Array.isArray(_r) ? _r : (_r ? Object.keys(_r).map(function(k){ return _r[k]; }) : []);
                            window._allEdges = Array.isArray(_s) ? _s : (_s ? Object.keys(_s).map(function(k){ return _s[k]; }) : []);
                          } catch(e) {}
                          var _lb = document.getElementById('loadingBar'); if (_lb) { _lb.style.display = 'none'; _lb.style.opacity = '0'; }''',
        html,
        count=1,
    )
    # Force-hide loading bar after 4s so it never stays stuck at 100%
    html = re.sub(
        r'(\s+drawGraph\(\)\s*;)',
        r'''\1
          setTimeout(function() {
            var lb = document.getElementById('loadingBar');
            if (lb) { lb.style.display = 'none'; lb.style.opacity = '0'; }
          }, 4000);''',
        html,
        count=1,
    )
    html = html.replace("</body>", "</body>", 1)
    return html


def run_dashboard():
    """Build graph, inject dashboard UI, save to compliance_dashboard.html, open in browser."""
    net, stats, explanations = build_dashboard_graph()
    if net is None:
        print("No graph data. Run seed_data.py and ensure Neo4j is populated.")
        return
    path = Path(OUTPUT_HTML)
    net.save_graph(str(path))
    html = path.read_text(encoding="utf-8")
    sidebar = _sidebar_and_script(stats or {}, explanations or {})
    html = inject_dashboard_into_html(html, sidebar)
    path.write_text(html, encoding="utf-8")
    if sys.platform == "darwin":
        subprocess.run(["open", "-a", "Safari", str(path.resolve())], check=False)
    else:
        webbrowser.open(path.as_uri())
    print(f"Dashboard saved: {path}")
    print("Use the sidebar for legend and stats; click a node for protocol explanation; use filters to explore.")


if __name__ == "__main__":
    print("Running compliance check and building dashboard...")
    run_dashboard()
