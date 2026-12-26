"""Natural-Language ECO & High-Speed Constraint Copilot for PF-CDRR (Option B).

Translates hardware engineers' natural-language instructions into auditable, machine-verifiable
routing & ECO constraint plans for `specctra_eco.py`, `clean_router.py`, and `appliance/server.py`:

  Example:
    "Lock all power, ground, clock, and DDR nets; rip only SPI and I2C buses;
     route with the clean zero-KiCad engine in 45s and enable high-speed BGA fanout
     with 0.05mm skew matching."

Architecture (Air-Gap-First + Optional Local/API LLM):
  1. Deterministic semantic compiler (zero network, zero GPU, 100% auditable) handles
     domain taxonomy (power/ground/clock/DDR/PCIe/USB/SerDes/Ethernet/SPI/I2C/UART/RF/analog),
     explicit net mentions, lock/rip clauses, engine selection, budget, skew target, and HDI vias.
  2. Optional OpenAI-compatible local/enterprise LLM refinement (`llm_url` or env
     `ECO_COPILOT_LLM_URL`, e.g. local Ollama/vLLM) with strict schema validation and
     automatic deterministic fallback.
  3. Board-grounded netlist resolution: resolves every rule against the board's actual net names
     and flags safety conflicts (e.g., an ECO rip target overlapping a locked power/clock rail).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.request
from pathlib import Path

# Domain net-group taxonomy grounded in real KiCad / Altium / Allegro / OrCAD schematics
NET_GROUP_PATTERNS: dict[str, str] = {
    "power": r"(^|[/_+-])(VCC|VDD|VBUS|VBAT|VREF|AVDD|DVDD|PVDD|VIN|VOUT|\+3V3|\+5V|\+12V|\+1V8|\+2V5|3V3|5V0|5V|1V8|1V2|PWR|POWER)",
    "ground": r"(^|[/_+-])(GND|AGND|DGND|PGND|GNDPWR|VSS|AVSS|DVSS|EARTH|SHIELD)",
    "clock": r"(^|[/_+-])(CLK|SCLK|MCLK|BCLK|LRCLK|REFCLK|XTAL|OSC|HSE|LSE|TCK)",
    "ddr": r"(^|[/_+-])(DDR|LPDDR|DQ[0-9]|DQS|DM[0-9]|CA[0-9]|CK_[TC]|CKE|ODT|RAS|CAS|WE_N|DRAM)",
    "pcie": r"(^|[/_+-])(PCIE|PCI_|PERST|REFCLK|SERDES|TX[0-9]|RX[0-9])",
    "usb": r"(^|[/_+-])(USB|D_P|D_N|DP|DM|USBSS|SSRX|SSTX|CC[12]|VBUS)",
    "ethernet": r"(^|[/_+-])(ETH|RGMII|RMII|MII|MDIO|MDC|TRXD|MDI[0-9])",
    "spi": r"(^|[/_+-])(SPI|MOSI|MISO|SCLK|SCK|CS_N|SS_N|NCS|/CS)",
    "i2c": r"(^|[/_+-])(I2C|SDA|SCL|/SDA|/SCL)",
    "uart": r"(^|[/_+-])(UART|TXD|RXD|USART|/TX|/RX|RS232|RS485)",
    "jtag": r"(^|[/_+-])(JTAG|SWD|TMS|TDI|TDO|TCK|SWDIO|SWCLK|NRST|RESET)",
    "rf": r"(^|[/_+-])(RF|RFIN|RFOUT|ANT|ANTENNA|SMA|LO_|IF_)",
    "analog": r"(^|[/_+-])(AIN|AOUT|ADC|DAC|VREF|BIAS|AGND|AVDD|MIC|SPK|AUDIO)",
    "diff_pair": r"(_P|_N|\+|\-|_DP|_DN|_TXP|_TXN|_RXP|_RXN)$",
}

GROUP_ALIASES: dict[str, list[str]] = {
    "power": ["power", "power rails", "power nets", "supply", "rails", "vcc", "vdd"],
    "ground": ["ground", "gnd", "gnd planes", "return"],
    "clock": ["clock", "clocks", "clk", "oscillator", "xtal"],
    "ddr": ["ddr", "ddr3", "ddr4", "ddr5", "lpddr", "lpddr4", "dram", "memory"],
    "pcie": ["pcie", "pci-e", "serdes", "high-speed", "high speed"],
    "usb": ["usb", "usb3", "usb-c", "usb2"],
    "ethernet": ["ethernet", "eth", "rgmii", "mdi"],
    "spi": ["spi", "spi bus"],
    "i2c": ["i2c", "i2c bus", "smbus"],
    "uart": ["uart", "serial", "rs232", "rs485"],
    "jtag": ["jtag", "swd", "debug"],
    "rf": ["rf", "antenna", "radio"],
    "analog": ["analog", "audio", "adc", "dac", "sensor"],
    "diff_pair": ["diff pair", "diff-pair", "differential", "diff pairs", "differential pairs"],
}


def extract_net_names_from_file(path: Path) -> list[str]:
    """Pure-Python netlist extractor supporting both `.kicad_pcb` and Specctra `.dsn`."""
    text = path.read_text(errors="replace")
    if path.suffix.lower() == ".dsn":
        # Parse `(network ... (net <name> ...))`
        nets = re.findall(r'\(\s*net\s+(?:"([^"]+)"|([^\s()]+))', text)
        return sorted({(a or b).strip() for a, b in nets if (a or b).strip()})
    # `.kicad_pcb`: top-level `(net <id> "<name>")`
    nets = re.findall(r'^\s*\(net\s+\d+\s+"([^"]+)"\s*\)', text, flags=re.MULTILINE)
    return sorted({n for n in nets if n})


def _extract_groups_in_clause(clause: str) -> list[str]:
    low = clause.lower()
    matched = []
    for grp, aliases in GROUP_ALIASES.items():
        for al in aliases:
            if re.search(rf"\b{re.escape(al)}\b", low):
                matched.append(grp)
                break
    return matched


def _extract_explicit_nets_in_clause(clause: str, board_nets: list[str] | None = None) -> list[str]:
    """Extract quoted, slash-prefixed, or exact board net names mentioned in a clause."""
    found: list[str] = []
    # Quoted tokens or backtick tokens
    for tok in re.findall(r'["`]([^"`]+)["`]', clause):
        t = tok.strip()
        if t and t not in found:
            found.append(t)
    # Explicit KiCad hierarchical slash nets like /DATA, /LE, /RFIN, /BUS_D0
    for tok in re.findall(r'(/[A-Za-z0-9_./+\-]+)', clause):
        t = tok.rstrip(".,;:")
        if t and t not in found:
            found.append(t)
    # Exact case-insensitive match against actual board netlist tokens (len >= 2)
    if board_nets:
        tokens = {t.strip(".,;:()[]{}") for t in re.split(r"[\s,]+", clause) if len(t.strip(".,;:()[]{}")) >= 2}
        tokens_up = {t.upper() for t in tokens}
        for bn in board_nets:
            if bn in tokens or bn.upper() in tokens_up:
                if bn not in found:
                    found.append(bn)
    return found


def _try_llm_parse(
    prompt: str,
    board_nets: list[str] | None,
    llm_url: str,
    llm_model: str,
    api_key: str | None = None,
) -> dict | None:
    """Optional OpenAI-compatible local/enterprise LLM structured parser."""
    sys_msg = (
        "You are a PCB routing constraint compiler. Return ONLY valid JSON with keys: "
        "engine ('clean'|'pns'|null), lock_nets (list[str]), lock_patterns (list[str]), "
        "eco_rip_nets (list[str]), lock_existing (bool), enable_highspeed (bool|null), "
        "allow_hdi_blind_vias (bool|null), skew_target_mm (float|null), time_budget_s (float|null)."
    )
    sample_nets = (board_nets or [])[:80]
    user_msg = f"Instruction: {prompt}\nBoard net names (sample): {sample_nets}"
    payload = {
        "model": llm_model,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        req = urllib.request.Request(llm_url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", content, flags=re.DOTALL)
        if m:
            return json.loads(m.group(0))
    except Exception:
        return None
    return None


def parse_eco_intent(
    prompt: str,
    *,
    board_nets: list[str] | None = None,
    llm_url: str | None = None,
    llm_model: str | None = None,
    api_key: str | None = None,
) -> dict:
    """Compile natural-language hardware routing/ECO prompt into an audited constraint plan."""
    text = prompt.strip()
    low = text.lower()
    parser_mode = "deterministic_offline"

    # Split into action clauses on semicolons / sentence breaks / "and rip" / "then"
    clauses = [c.strip() for c in re.split(r"[;\n]|(?:\.\s+)|\b(?:and then|but)\b", text, flags=re.IGNORECASE) if c.strip()]

    lock_nets: list[str] = []
    lock_patterns: list[str] = []
    eco_rip_nets: list[str] = []
    eco_rip_patterns: list[str] = []
    lock_existing = False
    engine: str | None = None
    enable_highspeed: bool | None = None
    allow_hdi_blind_vias: bool | None = None
    skew_target_mm: float | None = None
    time_budget_s: float | None = None

    # 1. Clause-level lock vs rip intent extraction
    for cl in clauses:
        cl_low = cl.lower()
        is_lock = bool(re.search(r"\b(lock|protect|freeze|keep|preserve|do not touch|don't touch)\b", cl_low))
        is_rip = bool(re.search(r"\b(rip|reroute|re-route|eco|repair|rework|unroute|redo)\b", cl_low))

        # Split compound clause if BOTH lock and rip appear in the same sentence
        sub_parts: list[tuple[str, str]] = []
        if is_lock and is_rip:
            # Split right before the rip verb
            m = re.search(r"\b(rip|reroute|re-route|eco|repair|rework|unroute|redo)\b", cl, flags=re.IGNORECASE)
            if m and m.start() > 0:
                sub_parts.append(("lock", cl[: m.start()].strip()))
                sub_parts.append(("rip", cl[m.start() :].strip()))
            else:
                sub_parts.append(("lock", cl))
        elif is_lock:
            sub_parts.append(("lock", cl))
        elif is_rip:
            sub_parts.append(("rip", cl))

        for role, part in sub_parts:
            part_low = part.lower()
            if role == "lock" and re.search(r"\b(all existing|all other|existing routed|everything else|rest of)\b", part_low):
                lock_existing = True
            if role == "rip" and re.search(r"\bonly\b", part_low):
                lock_existing = True

            grps = _extract_groups_in_clause(part)
            exp_nets = _extract_explicit_nets_in_clause(part, board_nets)
            if role == "lock":
                for g in grps:
                    pat = NET_GROUP_PATTERNS[g]
                    if pat not in lock_patterns:
                        lock_patterns.append(pat)
                for en in exp_nets:
                    if en not in lock_nets:
                        lock_nets.append(en)
            else:
                for g in grps:
                    pat = NET_GROUP_PATTERNS[g]
                    if pat not in eco_rip_patterns:
                        eco_rip_patterns.append(pat)
                for en in exp_nets:
                    if en not in eco_rip_nets:
                        eco_rip_nets.append(en)

    # 2. Global engine, budget, high-speed, HDI, and skew directives
    if re.search(r"\b(clean[- ]?room|zero[- ]?kicad|apache|clean engine|octi|fast engine|no kicad)\b", low):
        engine = "clean"
    elif re.search(r"\b(pns|kicad pns|max completion|full pns)\b", low):
        engine = "pns"

    if re.search(r"\b(high[- ]?speed|bga|dog[- ]?bone|diff[- ]?pair|differential|serpentine|skew|length match)\b", low):
        enable_highspeed = True
    if re.search(r"\b(no high[- ]?speed|disable high[- ]?speed)\b", low):
        enable_highspeed = False

    if re.search(r"\b(hdi|microvia|micro[- ]?via|blind via|buried via)\b", low):
        allow_hdi_blind_vias = True

    m_skew = re.search(r"(\d+(?:\.\d+)?)\s*(mm|mil|um)\s*(?:intra[- ]?pair\s*)?(?:skew|match|tolerance)", low)
    if not m_skew:
        m_skew = re.search(r"(?:skew|match|tolerance)\s*(?:of|to|within|<|<=)?\s*(\d+(?:\.\d+)?)\s*(mm|mil|um)", low)
    if m_skew:
        val = float(m_skew.group(1))
        unit = m_skew.group(2)
        skew_target_mm = val if unit == "mm" else (val * 0.0254 if unit == "mil" else val * 0.001)

    m_time = re.search(r"(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|min|mins|minute|minutes)\b", low)
    if m_time:
        val = float(m_time.group(1))
        unit = m_time.group(2)
        time_budget_s = val * 60.0 if unit.startswith("min") else val
        time_budget_s = max(5.0, min(600.0, time_budget_s))

    # 3. Optional Enterprise/Local LLM refinement (strictly schema-validated!)
    eff_llm_url = llm_url or os.environ.get("ECO_COPILOT_LLM_URL")
    eff_llm_model = llm_model or os.environ.get("ECO_COPILOT_LLM_MODEL", "llama3.1")
    if eff_llm_url:
        llm_out = _try_llm_parse(text, board_nets, eff_llm_url, eff_llm_model, api_key or os.environ.get("ECO_COPILOT_API_KEY"))
        if isinstance(llm_out, dict):
            parser_mode = f"llm_assisted:{eff_llm_model}"
            if llm_out.get("engine") in ("clean", "pns") and engine is None:
                engine = llm_out["engine"]
            for n in llm_out.get("lock_nets") or []:
                if isinstance(n, str) and n not in lock_nets:
                    lock_nets.append(n)
            for p in llm_out.get("lock_patterns") or []:
                if isinstance(p, str) and p not in lock_patterns:
                    lock_patterns.append(p)
            for n in llm_out.get("eco_rip_nets") or []:
                if isinstance(n, str) and n not in eco_rip_nets:
                    eco_rip_nets.append(n)
            if isinstance(llm_out.get("lock_existing"), bool):
                lock_existing = lock_existing or llm_out["lock_existing"]
            if isinstance(llm_out.get("enable_highspeed"), bool) and enable_highspeed is None:
                enable_highspeed = llm_out["enable_highspeed"]
            if isinstance(llm_out.get("allow_hdi_blind_vias"), bool) and allow_hdi_blind_vias is None:
                allow_hdi_blind_vias = llm_out["allow_hdi_blind_vias"]
            if isinstance(llm_out.get("skew_target_mm"), (int, float)) and skew_target_mm is None:
                skew_target_mm = float(llm_out["skew_target_mm"])
            if isinstance(llm_out.get("time_budget_s"), (int, float)) and time_budget_s is None:
                time_budget_s = max(5.0, min(600.0, float(llm_out["time_budget_s"])))

    # 4. Resolve against concrete board netlist (if provided) & audit safety conflicts!
    resolved_locked: list[str] = []
    resolved_ripped: list[str] = []
    warnings: list[str] = []
    if board_nets:
        bn_set = set(board_nets)
        l_set = {n for n in lock_nets if n in bn_set}
        r_set = {n for n in eco_rip_nets if n in bn_set}
        for pat in lock_patterns:
            rx = re.compile(pat, flags=re.IGNORECASE)
            l_set |= {n for n in board_nets if rx.search(n)}
        for pat in eco_rip_patterns:
            rx = re.compile(pat, flags=re.IGNORECASE)
            r_set |= {n for n in board_nets if rx.search(n)}
        # Expand eco_rip_patterns into concrete eco_rip_nets for specctra_eco.py!
        for rn in sorted(r_set):
            if rn not in eco_rip_nets:
                eco_rip_nets.append(rn)
        overlap = sorted(l_set & r_set)
        if overlap:
            warnings.append(
                f"Conflict resolved safely: {len(overlap)} net(s) matched both lock and rip "
                f"({overlap[:5]}). Kept LOCKED to protect critical rails."
            )
            r_set -= l_set
            eco_rip_nets = [n for n in eco_rip_nets if n not in l_set]
        resolved_locked = sorted(l_set)
        resolved_ripped = sorted(r_set)

    return {
        "parser_mode": parser_mode,
        "original_prompt": text,
        "engine": engine or "pns",
        "lock_nets": lock_nets,
        "lock_patterns": lock_patterns,
        "eco_rip_nets": eco_rip_nets,
        "lock_existing": lock_existing,
        "enable_highspeed": True if enable_highspeed is None else enable_highspeed,
        "allow_hdi_blind_vias": False if allow_hdi_blind_vias is None else allow_hdi_blind_vias,
        "skew_target_mm": skew_target_mm,
        "time_budget_s": time_budget_s if time_budget_s is not None else 60.0,
        "resolved_locked_nets": resolved_locked,
        "resolved_ripped_nets": resolved_ripped,
        "warnings": warnings,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("prompt", type=str, help="Natural-language ECO/routing instruction")
    ap.add_argument("--board", type=Path, default=None, help="Optional .kicad_pcb or .dsn for netlist resolution")
    ap.add_argument("--llm-url", type=str, default=None, help="Optional OpenAI-compatible local/API LLM URL")
    ap.add_argument("--llm-model", type=str, default="llama3.1")
    args = ap.parse_args()
    bn = extract_net_names_from_file(args.board) if (args.board and args.board.is_file()) else None
    plan = parse_eco_intent(args.prompt, board_nets=bn, llm_url=args.llm_url, llm_model=args.llm_model)
    print(json.dumps(plan, indent=2))


if __name__ == "__main__":
    main()
