"""DECISION 73 (owner 2026-11-17 7:03 / 7:04 PM CT): every Telegram message and phone push says which strategy is acting,
with the action in the headline: "Strat A bought Sloth", "Strat B sold JALU -$9.85 (-19%) (stop)",
"Strat A · Sloth passed the scanner", "Desk · …" for system messages. Text only: nothing here changes trading.

headline(kind, text) -> (who, title) where who is "Strat A" | "Strat B" | "Desk".
telegram(kind, text) -> the Telegram text: headline on line 1, the original message (tags stripped) below it.
"""
from __future__ import annotations
import re

_COPY_W = re.compile(r"^(Copy [A-Za-z0-9]{4,6})[: ]")
_MOM_W = re.compile(r"^(Momentum [A-D](?: \(paper\))?|Momentum)[: ]")   # DECISION 198
MONEY = r"([+-])\$([\d,]+(?:\.\d+)?) \(([+-]?[\d.]+)%\)"
LABELS = ("Momentum A", "Momentum B", "Momentum C (paper)", "Momentum D (paper)", "Momentum", "Copy A7NPQ", "YC Aggressive", "Young Coin (paper)", "Young Coin", "Strat A2.0", "Strat A", "Strat B", "Strat B2.0", "Wide Dip", "Hot Dip", "Quick Flip", "Desk")   # Hot Dip: DECISION 129   # Wide Dip: DECISION 125   # Strat A2.0: tuned A, PAPER (DECISION 105)   # Strat B2.0: 4H swing, DECISION 100


def who(kind: str, text: str) -> str:
    kind = kind or "info"
    first = (text or "").split("\n", 1)[0]
    if kind == "young_paper" or first.startswith("Young Coin (paper) "):   # DECISION 135: paper books, never Strat A
        return "Young Coin"                                                 # DECISION 156: headline is "Young Coin" now that it is LIVE
    if kind == "strat_mom" or _MOM_W.match(first):       # DECISION 198: Momentum A / B LIVE (C / D paper), never muted
        m = _MOM_W.match(first)
        return m.group(1) if m else "Momentum"
    if kind == "strat_cpy" or first.startswith(("Copy A7NPQ:", "Copy A7NPQ ")) or _COPY_W.match(first):   # DECISION 170: Copy A7NPQ LIVE, never muted
        m = _COPY_W.match(first)                                                  # DECISION 178: 'Copy 6WoM: ...' names the wallet
        return m.group(1) if m else "Copy A7NPQ"
    if kind == "strat_yca" or first.startswith(("YC Aggressive:", "YC Aggressive ")):   # DECISION 167: YC Aggressive LIVE, never muted
        return "YC Aggressive"
    if kind == "strat_yc" or first.startswith(("Young Coin:", "Young Coin ")):   # DECISION 156: Young Coin LIVE, never muted
        return "Young Coin"
    if kind == "strat_b2" or first.startswith("Strat B2.0 "):   # DECISION 100
        return "Strat B2.0"
    if kind == "strat_a2" or first.startswith("Strat A2.0 "):   # DECISION 105
        return "Strat A2.0"
    if kind == "strat_f" or first.startswith(("Wide Dip ", "Wide Dip:")):       # DECISION 125: never muted (not Strat A)
        return "Wide Dip"
    if kind == "strat_qf" or first.startswith(("Quick Flip ", "Quick Flip:")):      # DECISION 138: Quick Flip LIVE, never muted
        return "Quick Flip"
    if kind == "strat_hd" or first.startswith(("Hot Dip ", "Hot Dip:")):        # DECISION 129: Hot Dip LIVE, never muted
        return "Hot Dip"
    if kind == "strat_b" or first.startswith(("B LIVE · ", "STRATEGY B · ", "B PAPER · ")):
        return "Strat B"
    # A "Desk:" / "Desk ·" headline must stay Desk even when the transport kind is gmgn_alert.
    # Otherwise mute_paper_a would drop A2.0 resume/daily-kill alerts while Strat A is PAPER (DECISION 123).
    if first.startswith(("Desk:", "Desk · ", "Desk ")):
        return "Desk"
    if kind.startswith(("gmgn", "stage_")) or first.startswith(("GMGN · ", "PAPER · GMGN · ")):
        return "Strat A"
    return "Desk"


_TAGS = ("STRATEGY B · PAPER · ", "B LIVE · ", "B PAPER · ", "PAPER · GMGN · ", "GMGN · ", "PAPER · ", "RE-ENTRY · ",
         "🔁 RE-ENTRY · ", "OVERRIDE · ", "BYPASS · ", "SMALL · ")


def strip_tags(first: str) -> tuple[str, list[str]]:
    """Remove the old routing tags from a first line; returns (core, flags) with flags like 'paper', 're-entry'."""
    flags, t, changed = [], first.strip(), True
    while changed:
        changed = False
        for tg in _TAGS:
            if t.startswith(tg):
                t = t[len(tg):]
                changed = True
                if "PAPER" in tg:
                    flags.append("paper")
                if "RE-ENTRY" in tg:
                    flags.append("re-entry")
                if tg == "SMALL · ":
                    flags.append("small")
    return t.strip(), flags


def _money(sign, amt, pct):
    p = float(pct)
    ps = f"{p:+.0f}%" if abs(p) >= 10 else f"{p:+.1f}%"
    return f"{'−' if sign == '-' else '+'}${amt} ({ps})".replace("(-", "(−")


def _short(why):
    w = (why or "").strip()
    return {"trailing take-profit (desk)": "trail", "trailing take-profit": "trail", "server-side exit": "GMGN exit",
            "hard stop": "stop", "server-side stop": "stop", "stop (GMGN server-side)": "stop"}.get(w, w)


def _reason(r: str) -> str:
    return re.split(r" · | \(|, ", r or "")[0].strip()


def action(core: str) -> str | None:
    """Plain action phrase for a stripped first line, or None when no pattern fits."""
    t = core
    surge = ""
    m = re.match(r"^⚡ Surge \+?([\d.]+)% in (\w+) · (.*)$", t)
    if m:
        t, surge = m.group(3), f" ⚡+{m.group(1)}%"
    pats = [
        (r"^✅ Scanner pass · (.+?) · ", lambda m: f"· {m.group(1)} passed the scanner{surge}"),
        (r"^🛡️ Audit pass · (.+?)(?: · |$)", lambda m: f"· {m.group(1)} passed the audit{surge}"),
        (r"^🎯 Analyst pass · score (\d+) · (.+?)(?: · via .*)?$", lambda m: f"· {m.group(2)} passed the analyst (score {m.group(1)})"),
        (r"^Analyst · score (\d+) \(min (\d+)\) · (.+?)(?: · via .*)?$", lambda m: f"· {m.group(3)} scored {m.group(1)}, no buy"),
        (r"^⏳ Dip watch · (.+)$", lambda m: f"· waiting for a dip on {m.group(1)}"),
        (r"^🎯 Dip buy · (.+)$", lambda m: f"· dip reached on {m.group(1)}, buying"),
        (r"^🎯 Dip timeout · (.+)$", lambda m: f"· no dip on {m.group(1)}, buying at market"),
        (r"^Dip skipped · (.+)$", lambda m: f"skipped {m.group(1)} (dip)"),
        (r"^(?:🔁 )?RE-ENTRY watch · (.+?) bounced", lambda m: f"· {m.group(1)} bounced, re-entry check"),
        (r"^APPROVE\? (.+?)(?: \(([^)]*)\))?( · re-entry)?$", lambda m: f"· approve {m.group(1)}?"),
        (r"^(.+?): approval expired", lambda m: f"· {m.group(1)} approval expired, nothing bought"),
        (r"^(.+?): your manual buy is now managed", lambda m: f"· your manual buy {m.group(1)} is now protected"),
        (r"^ALERT (.+?): (.+)$", lambda m: f"⚠️ alert · {m.group(1)}"),
        (r"^(?:Buy|Buying) (.+?) (failed|unknown|error)\b", lambda m: f"⚠️ buy {m.group(2)} · {m.group(1)}"),
        (r"^Buying (.+?) · \$([\d,.]+)", lambda m: f"buying {m.group(1)} ${m.group(2)}"),
        (r"^(?:Bought|Buy) (.+?) · \$([\d,.]+)", lambda m: f"bought {m.group(1)} ${m.group(2)}"),
        (rf"^Sold (.+?) \((.+)\) · {MONEY}", lambda m: f"sold {m.group(1)} {_money(m.group(3), m.group(4), m.group(5))} ({_short(m.group(2))})"),
        (rf"^Sold (.+?) · (.+?) · {MONEY}", lambda m: f"sold {m.group(1)} {_money(m.group(3), m.group(4), m.group(5))} ({_short(m.group(2))})"),
        (rf"^(.+?) (?:sold|final result) \((.+)\) · {MONEY}", lambda m: f"sold {m.group(1)} {_money(m.group(3), m.group(4), m.group(5))} ({_short(m.group(2))})"),
        (r"^(.+?) sold, confirming result", lambda m: f"sold {m.group(1)}, confirming result"),
        (r"^(.+?): exits weren't attached, so I created a server-side (-[\d.]+%) stop", lambda m: f"set a {m.group(2)} stop on {m.group(1)}"),
        (r"^(.+?): .*?stop (-[\d.]+%) live on GMGN", lambda m: f"set a {m.group(2)} stop on {m.group(1)}"),
        (r"^(.+?): (.+?),? market-selling", lambda m: f"selling {m.group(1)} ({_short(_reason(m.group(2)))})"),
        (r"^Skipped (.+?): (.+)$", lambda m: f"skipped {m.group(1)} ({m.group(2)})"),
        (r"^Refused (.+?): (.+)$", lambda m: f"refused {m.group(1)}"),
        (r"^(.+?) hit the (-[\d.]+%) stop", lambda m: f"stopped {m.group(1)}"),
    ]
    for p, f in pats:
        m = re.match(p, t)
        if m:
            return f(m)
    return None


def headline(kind: str, text: str) -> tuple[str, str]:
    first = (text or "").split("\n", 1)[0]
    if (kind or "").startswith("gmgn_copy"):            # DECISION 95: "🔁 Copied buy · A" etc. is already the headline
        return "Strat A", first.strip()
    w = who(kind, text)
    core, flags = strip_tags(first)
    act = action(core) if w != "Desk" or kind in ("buy", "sell", "risk") else None
    if act is None:
        title = f"{w} · {core}"
    elif act.startswith("· "):
        title = f"{w} {act}"
    else:
        title = f"{w} {act}"
    if "paper" in flags:
        title += " · paper"
    if "small" in flags:                                 # DECISION 96: A's LIVE $5 hybrid scanner trades
        title += " · small"
    if "re-entry" in flags and "re-entry" not in title:
        title += " · re-entry"
    if "L8 skipped" in (text or "") and "L8 skipped" not in title:
        title += " · ⚠️ L8 skipped (rpc down)"
    return w, title


def is_labelled(text: str) -> bool:
    t = text or ""
    if t.startswith(tuple(f"{l} " for l in LABELS)):
        return True
    return t.startswith(("Desk:", "Wide Dip:", "Hot Dip:", "Quick Flip:", "Young Coin:", "YC Aggressive:")) or bool(_COPY_W.match(t))                     # "Desk: A2.0 kill hit" is already the headline


def telegram(kind: str, text: str) -> str:
    """Headline first, then the original message with its old routing tags removed. Idempotent."""
    if not text or is_labelled(text):
        return text
    _, title = headline(kind, text)
    first, _, rest = text.partition("\n")
    core, _ = strip_tags(first)
    body = core if core and not title.endswith(core) else ""
    return "\n".join(x for x in (title, body, rest) if x)


def mute_paper_a(s, kind: str, text: str) -> bool:
    """DECISION 114 (owner t618u): True = drop this Strat A trade/pipeline alert.
    Mute only while gmgn.mode is PAPER and gmgn.notify_when_paper is false.
    Strat A2.0, B, B2.0, Desk, and A's daily-kill / resume / relaunch alerts are never muted."""
    try:
        if not s or s["gmgn.notify_when_paper"] or s["gmgn.mode"] != "PAPER":
            return False
    except Exception:
        return False
    if who(kind, text) != "Strat A":
        return False
    first = (text or "").split("\n", 1)[0]
    if first.startswith(("Strat A stopped for the day", "Strat A resumed LIVE")):
        return False
    return True
