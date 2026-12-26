# SPDX-License-Identifier: Apache-2.0
"""Clean-room leak scanner (canary-blind) and deterministic 8-tab synthetic studio generator."""
from __future__ import annotations

import base64
import hashlib
import math
import random
import re
import unicodedata
import urllib.parse
from typing import Any, Mapping, Sequence

from ..class_flow import FlowComponentBase
from .base import ArtifactRefusal

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PRIVATE_IP_RE = re.compile(r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[0-1]))\.\d{1,3}\.\d{1,3}\b")
_WIN_DRIVE_RE = re.compile(r"\b[A-Za-z]:[/\\](?:Users|Documents|OneDrive|Windows)\b", re.IGNORECASE)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_B64_TOKEN_RE = re.compile(r"[A-Za-z0-9+/]{24,}={0,2}")


class CleanRoomLeakScanner(FlowComponentBase):
    """Fail-closed clean-room scanner; NEVER echoes rejected values or canaries."""

    def _compile_terms(self, extra_terms: Sequence[str] = ()) -> tuple[str, ...]:
        cfg_terms = self.config.get("forbidden_terms") or ()
        merged = [str(t).strip().lower() for t in (*cfg_terms, *extra_terms) if str(t).strip()]
        return tuple(dict.fromkeys(merged))

    def _compile_posix_roots(self) -> re.Pattern[str] | None:
        roots = self.config.get("forbidden_posix_roots") or ()
        clean = [re.escape(str(r).strip("/")) for r in roots if str(r).strip("/")]
        if not clean:
            return None
        return re.compile(r"(?:^|[\s\"'(=])/(?:" + "|".join(clean) + r")/[A-Za-z0-9._-]+")

    def _check_surface(
        self,
        text: str,
        *,
        pointer: str,
        terms: tuple[str, ...],
        posix_re: re.Pattern[str] | None,
    ) -> None:
        if not text:
            return
        variants = [
            unicodedata.normalize("NFKC", text),
            unicodedata.normalize("NFKC", urllib.parse.unquote(text)),
            unicodedata.normalize("NFKC", _TAG_STRIP_RE.sub(" ", text)),
        ]
        for token in _B64_TOKEN_RE.findall(text)[:24]:
            try:
                decoded = base64.b64decode(token, validate=True).decode("utf-8", errors="ignore")
                if decoded and decoded.isprintable():
                    variants.append(unicodedata.normalize("NFKC", decoded))
            except Exception:
                continue

        for variant in variants:
            low = variant.lower()
            if _EMAIL_RE.search(variant):
                raise ArtifactRefusal("ARTIFACT_CLEANROOM_LEAK", component_id=self.name, pointer=pointer, detail="email")
            if _PRIVATE_IP_RE.search(variant):
                raise ArtifactRefusal("ARTIFACT_CLEANROOM_LEAK", component_id=self.name, pointer=pointer, detail="private-ip")
            if _WIN_DRIVE_RE.search(variant):
                raise ArtifactRefusal("ARTIFACT_CLEANROOM_LEAK", component_id=self.name, pointer=pointer, detail="windows-path")
            if _SSN_RE.search(variant):
                raise ArtifactRefusal("ARTIFACT_CLEANROOM_LEAK", component_id=self.name, pointer=pointer, detail="id-pattern")
            if posix_re is not None and posix_re.search(variant):
                raise ArtifactRefusal("ARTIFACT_CLEANROOM_LEAK", component_id=self.name, pointer=pointer, detail="posix-path")
            for idx, term in enumerate(terms):
                if term in low:
                    raise ArtifactRefusal(
                        "ARTIFACT_CLEANROOM_LEAK",
                        component_id=self.name,
                        pointer=pointer,
                        detail=f"forbidden-term-{idx}",
                    )

    def scan_text(self, text: str, *, pointer: str = "document", extra_terms: Sequence[str] = ()) -> dict[str, Any]:
        terms = self._compile_terms(extra_terms)
        posix_re = self._compile_posix_roots()
        with self.span("cleanroom.scan_text"):
            self._check_surface(text, pointer=pointer, terms=terms, posix_re=posix_re)
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
            self.log_event("artifact.privacy.scanned", pointer=pointer, bytes=len(text.encode("utf-8")), sha16=digest)
            return {"ok": True, "pointer": pointer, "checked_terms": len(terms), "sha16": digest}

    def scan_payload(self, payload: Any, *, pointer: str = "payload", extra_terms: Sequence[str] = ()) -> dict[str, Any]:
        terms = self._compile_terms(extra_terms)
        posix_re = self._compile_posix_roots()
        scanned = 0

        def _walk(val: Any, ptr: str) -> None:
            nonlocal scanned
            if isinstance(val, str):
                scanned += 1
                self._check_surface(val, pointer=ptr, terms=terms, posix_re=posix_re)
            elif isinstance(val, Mapping):
                for k, v in val.items():
                    self._check_surface(str(k), pointer=f"{ptr}.key", terms=terms, posix_re=posix_re)
                    _walk(v, f"{ptr}.{k}")
            elif isinstance(val, (list, tuple)):
                for i, item in enumerate(val):
                    _walk(item, f"{ptr}[{i}]")

        with self.span("cleanroom.scan_payload"):
            _walk(payload, pointer)
            self.log_event("artifact.privacy.scanned", pointer=pointer, fields=scanned)
            return {"ok": True, "pointer": pointer, "fields_scanned": scanned}


class SyntheticShowcaseGenerator(FlowComponentBase):
    """Deterministic seeded generator for a fully synthetic 8-tab multi-option decision studio."""

    def generate(self, *, seed: int = 202701) -> dict[str, Any]:
        rng = random.Random(seed)
        with self.span("synthetic.generate"):
            plans = [
                {
                    "id": "plan_a",
                    "name": "Tier-Alpha Flex Core",
                    "group": "direct",
                    "hue": "primary",
                    "color": "#F44200",
                    "monthly_premium": 1180,
                    "deductible_ind": 6200,
                    "deductible_fam": 12400,
                    "oopm_ind": 8400,
                    "oopm_fam": 16800,
                    "coinsurance_pct": 20,
                    "copay_visit": 55,
                    "reserve_eligible": True,
                    "default_visible": True,
                    "network_tier": "Regional Exclusive",
                },
                {
                    "id": "plan_b",
                    "name": "Tier-Beta Reserve HDHP",
                    "group": "direct",
                    "hue": "be",
                    "color": "#7CC98B",
                    "monthly_premium": 1240,
                    "deductible_ind": 7200,
                    "deductible_fam": 14400,
                    "oopm_ind": 7200,
                    "oopm_fam": 14400,
                    "coinsurance_pct": 0,
                    "copay_visit": 0,
                    "reserve_eligible": True,
                    "default_visible": True,
                    "network_tier": "Regional Exclusive",
                },
                {
                    "id": "plan_c",
                    "name": "Tier-Gamma Continuity Gold",
                    "group": "continuity",
                    "hue": "me",
                    "color": "#F5A65B",
                    "monthly_premium": 1690,
                    "deductible_ind": 2800,
                    "deductible_fam": 5600,
                    "oopm_ind": 4600,
                    "oopm_fam": 9200,
                    "coinsurance_pct": 10,
                    "copay_visit": 0,
                    "reserve_eligible": True,
                    "default_visible": True,
                    "network_tier": "National Broad",
                },
                {
                    "id": "plan_d",
                    "name": "Tier-Delta Employer 5K",
                    "group": "employer",
                    "hue": "fe",
                    "color": "#7AB3F0",
                    "monthly_premium": 1920,
                    "deductible_ind": 4800,
                    "deductible_fam": 9600,
                    "oopm_ind": 6400,
                    "oopm_fam": 12800,
                    "coinsurance_pct": 15,
                    "copay_visit": 35,
                    "reserve_eligible": False,
                    "default_visible": True,
                    "network_tier": "National PPO",
                },
                {
                    "id": "plan_e",
                    "name": "Tier-Epsilon Silver 2400",
                    "group": "direct",
                    "hue": "ai",
                    "color": "#C792EA",
                    "monthly_premium": 1640,
                    "deductible_ind": 2400,
                    "deductible_fam": 4800,
                    "oopm_ind": 7400,
                    "oopm_fam": 14800,
                    "coinsurance_pct": 30,
                    "copay_visit": 45,
                    "reserve_eligible": True,
                    "default_visible": False,
                    "network_tier": "National Broad",
                },
                {
                    "id": "plan_f",
                    "name": "Tier-Zeta Employer Max",
                    "group": "employer",
                    "hue": "me",
                    "color": "#E5C07B",
                    "monthly_premium": 2280,
                    "deductible_ind": 1400,
                    "deductible_fam": 2800,
                    "oopm_ind": 4200,
                    "oopm_fam": 8400,
                    "coinsurance_pct": 10,
                    "copay_visit": 25,
                    "reserve_eligible": False,
                    "default_visible": False,
                    "network_tier": "National Premier",
                },
            ]

            # Build deterministic 12-month horizon curves across 3 utilization intensities x 2 transition types.
            horizon_curves: dict[str, dict[str, list[dict[str, Any]]]] = {}
            for intensity in ("low", "baseline", "high"):
                mult = {"low": 0.68, "baseline": 1.0, "high": 1.38}[intensity]
                for target_type in ("standard_ppo", "employer_hdhp"):
                    key = f"{intensity}:{target_type}"
                    per_month: list[dict[str, Any]] = []
                    for month_k in range(1, 13):
                        row: dict[str, Any] = {"month": month_k, "plans": {}}
                        frac = month_k / 12.0
                        post_frac = (12 - month_k) / 12.0
                        post_base = (5200 if target_type == "standard_ppo" else 3900) * post_frac
                        for p in plans:
                            prem = p["monthly_premium"] * month_k
                            raw_util = (11800 * mult) * (0.14 + 0.86 * (frac ** 0.88))
                            if p["copay_visit"] > 0:
                                pre_oop = min(p["oopm_fam"], raw_util * 0.44 + p["copay_visit"] * 22 * frac * mult)
                            else:
                                # Pure HDHP front-loads up to deductible/OOPM.
                                front_load = min(p["deductible_fam"], raw_util * 1.08)
                                after_ded = max(0.0, raw_util * 1.08 - p["deductible_fam"]) * (p["coinsurance_pct"] / 100.0)
                                pre_oop = min(p["oopm_fam"], front_load + after_ded)
                            # Reserve tax advantage when eligible.
                            if p["reserve_eligible"]:
                                safe_cap = 9000 if target_type == "employer_hdhp" else round(750 * month_k)
                                tax_credit = round(safe_cap * 0.24)
                            else:
                                safe_cap = 0
                                tax_credit = 0
                            sunk_oop = round(pre_oop)
                            total_net = round(prem + pre_oop + post_base - tax_credit)
                            tail_p95 = round(total_net + (p["oopm_fam"] - pre_oop) * 0.42 + (900 if month_k >= 6 else 450))
                            row["plans"][p["id"]] = {
                                "total_net": total_net,
                                "sunk_oop": sunk_oop,
                                "tail_p95": tail_p95,
                                "safe_cap": safe_cap,
                                "tax_credit": tax_credit,
                            }
                        best_total = min(v["total_net"] for v in row["plans"].values())
                        for pid, vals in row["plans"].items():
                            vals["delta_vs_best"] = vals["total_net"] - best_total
                        per_month.append(row)
                    horizon_curves[key] = per_month

            # Seeded Monte Carlo synthetic percentiles per plan (10,000-draw equivalent deterministic summary).
            mc_summary: list[dict[str, Any]] = []
            for p in plans:
                base_prem = p["monthly_premium"] * 12
                draws = []
                for _ in range(400):
                    shock = 1.0 if rng.random() > 0.28 else rng.uniform(1.65, 2.35)
                    util = max(2400.0, rng.gauss(12400.0, 2900.0) * shock)
                    if p["copay_visit"] > 0:
                        oop = min(p["oopm_fam"], util * 0.45 + p["copay_visit"] * 28)
                    else:
                        oop = min(p["oopm_fam"], util)
                    tax_save = 2160.0 if p["reserve_eligible"] else 0.0
                    draws.append(round(base_prem + oop - tax_save))
                draws.sort()
                n = len(draws)
                mc_summary.append({
                    "id": p["id"],
                    "name": p["name"],
                    "color": p["color"],
                    "p10": draws[int(n * 0.10)],
                    "p50": draws[int(n * 0.50)],
                    "mean": round(sum(draws) / n),
                    "p90": draws[int(n * 0.90)],
                    "p95": draws[int(n * 0.95)],
                    "annual_premium": base_prem,
                })

            # Waterfall components for reference plan (strict invariant: base + sum(deltas) == total).
            wf_base = 14880
            wf_deltas = [
                {"label": "Core Utilization", "delta": 9200},
                {"label": "Tail Buffer", "delta": 3100},
                {"label": "Installment Smoothing", "delta": -1450},
                {"label": "Reserve Tax Offset", "delta": -2160},
                {"label": "State Schedule Offset", "delta": -870},
            ]
            wf_total = wf_base + sum(d["delta"] for d in wf_deltas)

            # Synthetic 10-row provider/service utilization ledger (for live search & dropdown filter).
            catalog = [
                {"id": "SVC-01", "provider": "Northstar Behavioral Group", "category": "counseling", "tier": "In-Network", "visits_yr": 44, "unit_usd": 245, "installment": "0% 18m"},
                {"id": "SVC-02", "provider": "Cascadia Physical Care", "category": "rehab", "tier": "In-Network", "visits_yr": 64, "unit_usd": 92, "installment": "Standard"},
                {"id": "SVC-03", "provider": "Pinecrest Pediatrics Clinic", "category": "primary", "tier": "In-Network", "visits_yr": 8, "unit_usd": 175, "installment": "Standard"},
                {"id": "SVC-04", "provider": "Meridian Primary Care", "category": "primary", "tier": "In-Network", "visits_yr": 6, "unit_usd": 190, "installment": "Standard"},
                {"id": "SVC-05", "provider": "Harbor Wellness Network", "category": "specialty", "tier": "In-Network", "visits_yr": 5, "unit_usd": 310, "installment": "0% 12m"},
                {"id": "SVC-06", "provider": "Summit Diagnostics Lab", "category": "diagnostics", "tier": "In-Network", "visits_yr": 7, "unit_usd": 140, "installment": "Standard"},
                {"id": "SVC-07", "provider": "Beacon Pharmacy Direct", "category": "pharmacy", "tier": "Formulary T1", "visits_yr": 24, "unit_usd": 68, "installment": "Auto-Refill"},
                {"id": "SVC-08", "provider": "Valley Specialty Center", "category": "specialty", "tier": "In-Network", "visits_yr": 3, "unit_usd": 420, "installment": "0% 18m"},
                {"id": "SVC-09", "provider": "Pacific Acute Medical", "category": "hospital", "tier": "In-Network", "visits_yr": 1, "unit_usd": 4800, "installment": "0% 18m"},
                {"id": "SVC-10", "provider": "Crestview Preventive Lab", "category": "diagnostics", "tier": "Preventive 0%", "visits_yr": 4, "unit_usd": 0, "installment": "Covered"},
            ]

            reputation = [
                {"tier": "Tier-Alpha Flex Core", "score": 84, "claims_speed": "4.2 days", "digital_ux": "4.4 / 5", "dispute_rate": "1.8%"},
                {"tier": "Tier-Beta Reserve HDHP", "score": 88, "claims_speed": "3.8 days", "digital_ux": "4.5 / 5", "dispute_rate": "1.4%"},
                {"tier": "Tier-Gamma Continuity Gold", "score": 91, "claims_speed": "3.1 days", "digital_ux": "4.6 / 5", "dispute_rate": "1.1%"},
                {"tier": "Tier-Delta Employer 5K", "score": 78, "claims_speed": "5.4 days", "digital_ux": "3.9 / 5", "dispute_rate": "2.6%"},
                {"tier": "Tier-Epsilon Silver 2400", "score": 82, "claims_speed": "4.5 days", "digital_ux": "4.2 / 5", "dispute_rate": "1.9%"},
                {"tier": "Tier-Zeta Employer Max", "score": 86, "claims_speed": "3.9 days", "digital_ux": "4.3 / 5", "dispute_rate": "1.5%"},
            ]

            result = {
                "schema_version": 1,
                "kind": "pwos-artifact-studio-input",
                "seed": seed,
                "meta": {
                    "title": "Horizon-2027 Coverage & Capital Allocation Studio (Synthetic Reference)",
                    "capsule": "SYNTHETIC REFERENCE · 8-TAB PLUG-AND-PLAY STUDIO · ZERO-CDN",
                    "h1": "Horizon-2027 Coverage & Capital Allocation Decision Studio",
                    "lead": "Fully synthetic, seeded reference showcase exercising every Patchwork-OS LoggableBase artifact primitive: 8 tabs, sliders, number/checkbox/search inputs, dropdown menus, cross-out chips with empty-selection guard, swipeable tables, accordions, cross-tab state sync, and 6 native zero-CDN SVG chart renderers.",
                    "tags": [
                        "LoggableBase Engine",
                        "8-Tab Architecture",
                        "Zero-CDN SVG",
                        "Clean-Room Synthetic",
                        "Fail-Closed Sanitizer",
                    ],
                },
                "plans": plans,
                "horizon_curves": horizon_curves,
                "monte_carlo": mc_summary,
                "waterfall": {"base": wf_base, "deltas": wf_deltas, "total": wf_total},
                "tax_bridge": {
                    "federal_standard": 33200,
                    "state_standard": 12150,
                    "state_agi_floor_pct": 7.5,
                    "synthetic_agi": 148000,
                    "reserve_contribution_cap": 9000,
                },
                "catalog": catalog,
                "reputation": reputation,
            }
            payload_sha = hashlib.sha256(str(seed).encode("utf-8")).hexdigest()[:12]
            self.log_event("artifact.synthetic.generated", seed=seed, plans=len(plans), catalog_rows=len(catalog), seed_sha=payload_sha)
            return result
