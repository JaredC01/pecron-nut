"""Read dashboard settings. A site without node URLs waits for pairing."""

import configparser

INTS = ("https_port", "detail_days", "summary_days", "session_idle_min", "session_max_days")


def load(path):
    path = str(path).replace("config.yaml", "config.ini")
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    if not cp.read(path):
        raise SystemExit(f"config not found: {path}")
    out = {}
    if cp.has_section("dashboard"):
        for k, v in cp["dashboard"].items():
            out[k] = int(v) if k in INTS else v
    out["tls_names"] = [x.strip() for x in str(out.get("tls_names", "")).split(",") if x.strip()]
    out["sites"] = []
    for s in cp.sections():
        if s.startswith("site:"):
            urls = [u.strip() for u in cp[s].get("node_url", "").split(",") if u.strip()]
            out["sites"].append({"id": s.split(":", 1)[1].strip(), "name": cp[s].get("name", s),
                                 "node_url": urls[0] if urls else None, "node_urls": urls})
    if not out["sites"]:
        raise SystemExit("config has no [site:<id>] sections")
    return out
