#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Daily MC audit report — read-only summary of a segmented MC batch payload.

Called by ``fx_monte_carlo.main()`` right after the unified ``mc_<TF>_all_pairs_*.json``
is saved, so every run also drops a human-readable Markdown + machine-readable JSON
audit under ``mc_results/audit/``.

Pure read-only / fail-safe: it only consumes the in-memory payload, never mutates it,
never touches downstream consumers (the trading bot), and its failure must never break
the MC run (the caller wraps the call in try/except).

What it surfaces (one file per run, keyed by timeframe + timestamp):
  * regime distribution (STRONG MOMENTUM / NEUTRAL / CONSOLIDATION RANGE …)
  * belief verdicts: who clears tau, and WHY the rest are NO_EDGE
    (edge_below_tau / narrow_range / degenerate)
  * the STRONG subset split by direction (p_up vs p_down)
  * per-currency net exposure of that directional basket
    (the "12 STRONG pairs are really ~3 currency themes" view)
  * freshness (expiry) of the belief readings

Usage (manual, for testing):
    python audit_report.py mc_results/mc_D_all_pairs_20261130_0000.json
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Mirrors the frozen gate in prob_mc_segment.py (FROZEN v1.0). Kept as a local
# constant so this module stays import-light and independent of the MC engine.
MIN_WIDTH_PCT_GATE = 1.2
AUDIT_SCHEMA_VERSION = 1
AUDIT_SUBDIR = "audit"


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _pair_code(pair_key: str) -> str:
    return pair_key[:-2] if pair_key.endswith("=X") else pair_key


def _split_ccy(pair_key: str) -> Tuple[str, str]:
    code = _pair_code(pair_key)
    return code[:3], code[3:6]


def _direction(p_up: float, p_down: float) -> str:
    if p_up > p_down:
        return "UP"
    if p_down > p_up:
        return "DOWN"
    return "FLAT"


def _range_90_pct(rec: Dict[str, Any]) -> Optional[float]:
    q = ((rec.get("distribution") or {}).get("quantiles") or {})
    price = rec.get("current_price")
    try:
        lo, hi, px = float(q["0.05"]), float(q["0.95"]), float(price)
    except (KeyError, TypeError, ValueError):
        return None
    if px <= 0:
        return None
    return (hi - lo) / px * 100.0


def _is_degenerate(rec: Dict[str, Any]) -> bool:
    return bool((rec.get("distribution") or {}).get("degenerate", False)) or bool(
        (rec.get("prob_bands") or {}).get("degenerate", False)
    )


def _no_edge_reason(rec: Dict[str, Any], tau: float) -> str:
    """Classify why a pair is NO_EDGE (mirrors prob_mc_segment.annotate_pair)."""
    if _is_degenerate(rec):
        return "degenerate"
    rng = _range_90_pct(rec)
    if rng is None or rng < MIN_WIDTH_PCT_GATE:
        return "narrow_range"
    belief = rec.get("belief") or {}
    edge = belief.get("edge") or {}
    if float(edge.get("value", 0.0)) < tau:
        return "edge_below_tau"
    return "other"


# --------------------------------------------------------------------------- #
# core: build the audit dict from a segmented payload
# --------------------------------------------------------------------------- #
def build_audit(payload: Dict[str, Any]) -> Dict[str, Any]:
    results = payload.get("results") or {}
    meta = payload.get("metadata") or payload
    tau = float(
        (meta.get("annotation") or {}).get("threshold_tau")
        or (meta.get("fib_segmentation") or {}).get("threshold_tau")
        or 0.55
    )

    regime_counts: Dict[str, int] = {}
    passing: List[Dict[str, Any]] = []
    reasons: Dict[str, int] = {"edge_below_tau": 0, "narrow_range": 0, "degenerate": 0, "other": 0}
    flagged: List[Dict[str, Any]] = []
    strong: List[Dict[str, Any]] = []
    net_all: Dict[str, int] = {}
    net_strong: Dict[str, int] = {}
    expiries: List[str] = []

    for pair_key, rec in sorted(results.items()):
        if not isinstance(rec, dict):
            continue
        regime = str(rec.get("regime", "UNKNOWN"))
        regime_counts[regime] = regime_counts.get(regime, 0) + 1

        p_up = float(rec.get("p_up", 0.0))
        p_down = float(rec.get("p_down", 0.0))
        direction = _direction(p_up, p_down)
        belief = rec.get("belief") or {}
        verdict = belief.get("verdict", "NO_EDGE")
        edge = belief.get("edge") or {}
        if belief.get("expires_utc"):
            expiries.append(str(belief["expires_utc"]))

        row = {
            "pair": _pair_code(pair_key),
            "regime": regime,
            "direction": direction,
            "p_up": p_up,
            "p_down": p_down,
            "confidence": round(abs(p_up - p_down), 1),
            "ann_drift_pct": rec.get("ann_drift_pct"),
            "range_90_pct": round(_range_90_pct(rec) or 0.0, 3),
            "posterior_argmax": edge.get("argmax"),
            "posterior_value": edge.get("value"),
            "verdict": verdict,
        }

        # per-currency signed exposure (pair-count): UP -> +base/-quote, DOWN -> -base/+quote
        base, quote = _split_ccy(pair_key)
        if direction in ("UP", "DOWN"):
            sign = 1 if direction == "UP" else -1
            net_all[base] = net_all.get(base, 0) + sign
            net_all[quote] = net_all.get(quote, 0) - sign

        if verdict in ("UP", "DOWN"):
            passing.append(row)
        else:
            reason = _no_edge_reason(rec, tau)
            reasons[reason] = reasons.get(reason, 0) + 1
            if reason in ("degenerate", "narrow_range"):
                flagged.append({**row, "flag": reason})

        if "STRONG MOMENTUM" in regime.upper():
            strong.append(row)
            if direction in ("UP", "DOWN"):
                sign = 1 if direction == "UP" else -1
                net_strong[base] = net_strong.get(base, 0) + sign
                net_strong[quote] = net_strong.get(quote, 0) - sign

    strong.sort(key=lambda r: r["confidence"], reverse=True)
    passing.sort(key=lambda r: (r.get("posterior_value") or 0.0), reverse=True)

    expires = max(expiries) if expiries else None
    return {
        "schema_version": AUDIT_SCHEMA_VERSION,
        "timeframe": meta.get("timeframe"),
        "generated_utc": meta.get("generated_utc"),
        "simulations": meta.get("simulations"),
        "forecast": meta.get("forecast"),
        "total_pairs": len(results),
        "threshold_tau": tau,
        "belief_expires_utc": expires,
        "regime_distribution": dict(sorted(regime_counts.items(), key=lambda kv: -kv[1])),
        "belief": {
            "passing_count": len(passing),
            "no_edge_count": sum(reasons.values()),
            "no_edge_reasons": reasons,
            "passing": passing,
        },
        "strong_momentum": {
            "count": len(strong),
            "bullish": [r for r in strong if r["direction"] == "UP"],
            "bearish": [r for r in strong if r["direction"] == "DOWN"],
            "pairs": strong,
        },
        "currency_net_pairs": {
            "all": dict(sorted(net_all.items(), key=lambda kv: -abs(kv[1]))),
            "strong_momentum": dict(sorted(net_strong.items(), key=lambda kv: -abs(kv[1]))),
        },
        "flagged": flagged,
        "note": (
            "belief.posterior == prior: the producer-side regime likelihood is a "
            "uniform 1/3 (see prob_mc_segment.derive_belief), so belief carries no "
            "regime direction evidence. Direction here uses p_up vs p_down, the sole "
            "truth source. Values expire at belief_expires_utc."
        ),
    }


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def _fmt_net(net: Dict[str, int]) -> str:
    if not net:
        return "_(none)_"
    return ", ".join(f"{ccy} {v:+d}" for ccy, v in net.items())


def render_markdown(audit: Dict[str, Any]) -> str:
    tf = audit.get("timeframe")
    lines: List[str] = []
    lines.append(f"# MC audit — {tf} {audit.get('generated_utc')}")
    lines.append("")
    lines.append(
        f"- pairs: **{audit.get('total_pairs')}** | sims: {audit.get('simulations')} | "
        f"forecast: {audit.get('forecast')} | tau: **{audit.get('threshold_tau')}**"
    )
    lines.append(f"- belief expires: `{audit.get('belief_expires_utc')}`")
    lines.append("")

    lines.append("## 1. Regime distribution")
    lines.append("")
    lines.append("| Regime | Pairs |")
    lines.append("|---|---:|")
    for regime, n in (audit.get("regime_distribution") or {}).items():
        lines.append(f"| {regime} | {n} |")
    lines.append("")

    belief = audit.get("belief") or {}
    lines.append("## 2. Belief verdicts")
    lines.append("")
    lines.append(
        f"- passing (>= tau): **{belief.get('passing_count')}** | "
        f"NO_EDGE: **{belief.get('no_edge_count')}**"
    )
    reasons = belief.get("no_edge_reasons") or {}
    lines.append(
        "- NO_EDGE reasons: "
        + ", ".join(f"{k}={v}" for k, v in reasons.items())
    )
    lines.append("")
    if belief.get("passing"):
        lines.append("| Pair | Dir | Verdict | Posterior | p_up | p_down |")
        lines.append("|---|---|---|---:|---:|---:|")
        for r in belief["passing"]:
            lines.append(
                f"| {r['pair']} | {r['direction']} | **{r['verdict']}** | "
                f"{r.get('posterior_value')} | {r['p_up']} | {r['p_down']} |"
            )
    else:
        lines.append("_No pair clears tau._")
    lines.append("")

    sm = audit.get("strong_momentum") or {}
    lines.append(f"## 3. STRONG MOMENTUM split (n={sm.get('count')})")
    lines.append("")
    lines.append(f"- bullish (p_up > p_down): **{len(sm.get('bullish') or [])}**")
    lines.append(f"- bearish (p_down > p_up): **{len(sm.get('bearish') or [])}**")
    lines.append("")
    lines.append("| Pair | Dir | p_up | p_down | Ann drift % | Range90 % | Posterior | Verdict |")
    lines.append("|---|---|---:|---:|---:|---:|---|---|")
    for r in sm.get("pairs") or []:
        lines.append(
            f"| {r['pair']} | {r['direction']} | {r['p_up']} | {r['p_down']} | "
            f"{r.get('ann_drift_pct')} | {r.get('range_90_pct')} | "
            f"{r.get('posterior_argmax')} {r.get('posterior_value')} | {r['verdict']} |"
        )
    lines.append("")

    net = audit.get("currency_net_pairs") or {}
    lines.append("## 4. Currency net exposure (pair-count)")
    lines.append("")
    lines.append(f"- all pairs: {_fmt_net(net.get('all') or {})}")
    lines.append(f"- STRONG only: {_fmt_net(net.get('strong_momentum') or {})}")
    lines.append("")

    flagged = audit.get("flagged") or []
    lines.append(f"## 5. Flagged ({len(flagged)})")
    lines.append("")
    if flagged:
        lines.append("| Pair | Flag | Range90 % |")
        lines.append("|---|---|---:|")
        for r in flagged:
            lines.append(f"| {r['pair']} | {r['flag']} | {r.get('range_90_pct')} |")
    else:
        lines.append("_None._")
    lines.append("")
    lines.append("> " + str(audit.get("note")))
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# entry point used by fx_monte_carlo.main()
# --------------------------------------------------------------------------- #
def write_audit_report(
    payload: Dict[str, Any],
    results_dir: Path,
    stamp: str,
) -> Tuple[Path, Path]:
    """Write ``mc_results/audit/audit_<TF>_<stamp>.{md,json}``; return both paths."""
    audit = build_audit(payload)
    tf = audit.get("timeframe") or "X"
    out_dir = Path(results_dir) / AUDIT_SUBDIR
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / f"audit_{tf}_{stamp}.json"
    md_path = out_dir / f"audit_{tf}_{stamp}.md"

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(audit, f, indent=2, ensure_ascii=False)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(render_markdown(audit))

    return md_path, json_path


def _main(argv: List[str]) -> int:
    if len(argv) != 2:
        print("usage: python audit_report.py <mc_results/mc_<TF>_all_pairs_*.json>")
        return 2
    src = Path(argv[1])
    with open(src, "r", encoding="utf-8") as f:
        payload = json.load(f)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    md_path, json_path = write_audit_report(payload, src.parent, stamp)
    print(f"audit written → {md_path}")
    print(f"audit written → {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
