"""Forensic interpretation of Site Sentinel evidence."""

import re

INVESTIGATOR_VERSION = "1.0.0"


class Investigator:
    def __init__(self, agent_ref, service_name, all_events):
        self.agent = agent_ref
        self.service_name = service_name
        self.all_events = all_events

    def add_specific_findings(self, findings):
        self.agent.log(f"Running SITE-SENTINEL forensic investigator v{INVESTIGATOR_VERSION}")
        event = next(
            (
                item for item in reversed(self.all_events)
                if item.get("service_name") == "site_sentinel"
                and str(item.get("severity", "")).upper() == "CRITICAL"
            ),
            {},
        )
        status = str(event.get("status", "UNKNOWN"))
        metrics = event.get("metrics", {}) or {}
        if status == "PUBLIC_CONTENT_MISMATCH":
            summary = (
                "Public page content failed its required marker check. The site may "
                "be serving an error template, stale cache, or incomplete deployment."
            )
        elif status == "SITE_UNAVAILABLE":
            if isinstance(metrics.get("origin"), dict):
                summary = "The configured public and origin probes failed their checks."
            else:
                summary = "The public probe failed; no origin probe evidence was supplied."
            summary += (
                " Review each probe's HTTP status, error type, phase and timing. "
                "A body-read failure can occur after HTTP 200; these observations "
                "alone do not establish the cause or a site-wide outage."
            )
        else:
            summary = f"Site Sentinel confirmed a critical condition: {status}."

        for name in ("public", "origin"):
            probe = metrics.get(name)
            if not isinstance(probe, dict):
                continue
            fields = []
            for key, label in (("status", "HTTP status"), ("error", "error type"),
                               ("phase", "phase"), ("elapsed_ms", "elapsed ms"),
                               ("observed_at_utc", "observed UTC"),
                               ("body_complete", "body complete"),
                               ("transport_ok", "transport OK"),
                               ("content_ok", "content OK"), ("assets_ok", "assets OK")):
                value = probe.get(key)
                if isinstance(value, (str, int, float, bool)):
                    fields.append(f"{label}={str(value)[:100]}")
            chain = probe.get("error_chain")
            if isinstance(chain, list):
                types = [item for item in chain[:4]
                         if isinstance(item, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", item)]
                if types:
                    fields.append("error chain=" + " -> ".join(types))
            summary += f"\n{name.capitalize()} probe: " + (", ".join(fields) or "details unavailable") + "."

        traffic = metrics.get("traffic", {}) or {}
        top_ips = traffic.get("top_ips", []) or []
        if top_ips:
            leaders = ", ".join(
                f"{item.get('ip')} ({item.get('rpm', 0)} rpm, "
                f"{item.get('unique_paths', 0)} paths, "
                f"errors={float(item.get('error_ratio', 0)):.0%})"
                for item in top_ips[:5]
            )
            summary += f"\nTop request sources: {leaders}."
        if metrics.get("cpu_pct") is not None:
            summary += (
                f"\nServer pressure: CPU={metrics.get('cpu_pct')}%, "
                f"memory={metrics.get('memory_pct')}%, "
                f"load/core={metrics.get('load_per_cpu')}."
            )
        findings.insert(0, f"**Concise Analysis:**\n---\n{summary}\n"
                           f"Site Sentinel investigator v{INVESTIGATOR_VERSION}\n---")
        return findings
