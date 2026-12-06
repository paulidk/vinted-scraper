"""RAM sticks: points = GB, so the value is "GB per 100 €".

Reads the total size of a stick or kit ("32GB (2x16GB)", "2 × 8 GB", "Lot de 2 barrettes 8 Go"),
the DDR generation, SO-DIMM vs. desktop DIMM and the speed, and rejects what doesn't fit the
machine: the wrong generation or module type, too few GB, more sticks than free slots.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..models import Listing
from .base import Score
from .specs import _UPGRADE_LIMIT, _VARIANTS, DEFECT, OFFSITE, _base_variant, payment_reject, pickup_only

_UNIT = r"(?:gb|go|g)\b"
_STICK_SIZES = (1, 2, 4, 8, 12, 16, 24, 32, 48, 64, 128)
# "2x16GB", "2 × 8 GB", "4x 16GB"; "(2x16)" and "(8x2)" without a unit, next to a size elsewhere
_KIT = re.compile(rf"\b(\d)\s*[x×]\s*(\d{{1,3}})\s*{_UNIT}|\b(\d{{1,3}})\s*{_UNIT}\s*[x×]\s*(\d)\b"
                  r"|\((\d{1,2})\s*[x×]\s*(\d{1,2})\)|\b(\d)\s*[x×]\s*(\d{1,2})\b(?!\s*(?:mhz|mt|pin))")
_SIZE = re.compile(rf"(?<![\d.,x×])(\d{{1,3}})\s*{_UNIT}")
_TOTAL = re.compile(rf"(\d{{1,3}})\s*{_UNIT}\s*\(?(?:gesamt|insgesamt|total|totale|in\s*total)"
                    rf"|(?:gesamt|insgesamt|total|totale)\s*:?\s*(\d{{1,3}})\s*{_UNIT}")
# "2x Samsung 8GB", "Lot de 2 barrettes", "2 Riegel", "Paar"
_COUNT = re.compile(r"(?<![\w.,])(\d)\s*[x×]\s+(?!\d)|\blot\s*(?:de|of|di)?\s*(\d)\b"
                    r"|\b(\d)\s*(?:x\s*)?(?:barrettes?|riegel|module?s?|sticks?|stück|stk|pcs|pezzi|moduli|memorie|memoria|banchi|reepjes|kości)\b")
# The title names the price of the whole set, so the listing price is for one stick
_PRICE_FOR_SET = re.compile(r"\d+\s*(?:€|eur\w*)\s*(?:für|fuer|for|pour|per)\s*(?:alle\s*|all\s*|les\s*)?\d")
_PAIR = re.compile(r"\b(paar|pair|paire|coppia|par)\b")
# "DDR4", "DDR4L", "dd4" (typo), "PC4-2666V", "PC3L-12800"
_DDR = re.compile(r"\bddr\s*(\d)l?\b|\bddr(\d)l?-|\bdd(\d)\b|\bpc(\d)l?[\s-]*\d{4,5}|\bpc([345])l?\b")
SPEEDS = (1066, 1333, 1600, 1866, 2133, 2400, 2666, 2933, 3200, 3600, 4800, 5200, 5600, 6000, 6400)
# "2666 MHz", "DDR4-3200", "PC4-2400T", or a bare standard speed ("so-dimm 2x8 GB 3200")
# A bare speed may carry its JEDEC bin letter: "2666V", "2400T", "3200AA"
_MHZ = re.compile(r"\b(\d{4})\s*(?:mhz|mt/?s)|\bddr\d\w?-(\d{4})\b|\bpc\dl?[\s-]*(\d{4,5})"
                  rf"|\b({'|'.join(map(str, SPEEDS))})(?:aa|[pqrtuvwy])?\b(?!\s*(?:gb|go|€|eur))")
# Dealer lists without slashes: "UDIMM 4 8 16 32 GB" is priced for the smallest
_SPACED_VARIANTS = re.compile(r"(?<![\w.,])\d{1,3}(?:[\s,]+\d{1,3}){2,}\s*(?:gb|go)\b")
# Kingston's "Impact" line is SO-DIMM only
SODIMM = re.compile(r"\b(so-?\s*dimm|sodim+|sodim|so\s*-\s*dimm|260[\s-]*(?:pin|polig|broches)|laptop\w*|notebook\w*|"
                    r"portable|portatil\w*|portátil|macbook|nuc|mini[\s-]?pc|impact)\b")
# A bare "DIMM" is a desktop stick, but not the "dimm" of "so-dimm" / "so dimm"
DIMM = re.compile(r"\b(u-?dimm|desktop|288[\s-]*(?:pin|polig|broches)|pc\s*fisso|de\s*bureau|(?<!so-)(?<!so )(?<!so - )dimm)\b")
# Product lines that are mostly desktop sticks: "Ram Laptop G-Skill Ripjaws" is still a laptop stick
DIMM_LINE = re.compile(r"\b(lpx|fury\s*beast|ripjaws|trident|dominator|aegis|flare|sniper|spectrix|gammix|vulcan|t-?force|"
                       r"tower|rgb)\b")
_NOT = r"(?<!non-)(?<!non )(?<!kein )(?<!keine )(?<!ohne )(?<!no )"
ECC = re.compile(_NOT + r"\becc\b")
# Registered / load-reduced sticks only run in server boards. "[12]Rx4" chips are RDIMM-only; JEDEC codes
# end in R ("PC4-2133P-R", "PC3L-12800R"). ECC UDIMMs ("PC4-2666V-E", "ECC Unbuffered") run in most desktops.
REGISTERED = re.compile(_NOT + r"(?<!un)(?<!un-)\b(registered|reg|r-?dimm|lr-?dimm|rdimm|lrdimm|load\s*reduced|buffered|"
                        r"[1248]rx4|pc[34]l?-\d{4,5}[a-z]{0,2}-r\w*|pc3l?-\d{5}r)\b")
SERVER = re.compile(_NOT + r"\b(server|serveur|hpe)\b")  # "Desktop RAM, kein Server RAM"
UNBUFFERED = re.compile(r"\b(u-?dimm|unbuffered|un-buffered|ungepuffert|non-?\s*reg\w*|pc[34]l?-\d{4,5}[a-z]{0,2}-[eu])\b")
# Titles that are about RAM at all: worth reading the description when they don't say the size
RAMISH = re.compile(r"\b(ram|ddr\s*\d|arbeitsspeicher|speicher|memoria|mémoire|memoire|barrettes?|riegel|geheugen|pamięć|"
                    r"dimm|so-?dimm|corsair|vengeance|g\.?\s*skill|kingston|hyperx|crucial|ballistix|patriot|teamgroup|"
                    r"t-?force|adata|xpg)\b")
# A whole laptop or PC that merely lists its RAM.
# Model names don't count: sticks are often sold as "aus ThinkPad ausgebaut".
MACHINE = re.compile(r"\b(?:i[3579](?:[\s-]?\d{3,5}\w*)?|intel\s*core|core\s*i\d|ryzen|celeron|pentium|ssd|hdd|nvme|"
                     r"windows|win\s*1[01])\b"
                     r"|\b\d{2}(?:[.,]\d)?\s*(?:zoll|pouces|inch\b|\")")


@dataclass
class Memory:
    gb: float | None = None
    sticks: int = 1
    ddr: int | None = None
    module: str | None = None  # "sodimm", "dimm" or None if the listing doesn't say
    mhz: int | None = None
    ecc: bool = False
    registered: bool = False
    machine: bool = False
    defect: bool = False
    offsite: bool = False

    def summary(self) -> str:
        size = "?GB" if self.gb is None else f"{self.gb:g}GB"
        if self.sticks > 1 and self.gb and self.gb % self.sticks == 0:
            size += f" ({self.sticks}x{self.gb / self.sticks:g}GB)"
        parts = [size, f"DDR{self.ddr}" if self.ddr else "DDR?", {"sodimm": "SO-DIMM", "dimm": "DIMM"}.get(self.module or "", "module?")]
        if self.mhz:
            parts.append(f"{self.mhz}MHz")
        parts += [flag for flag in ("registered" if self.registered else "ecc", "machine", "defect", "offsite")
                  if getattr(self, flag)]
        return " ".join(parts)


# Two-digit speed codes in part numbers: "KF432C16" = DDR4-3200, "KVR26N19" = 2666
_SPEED_CODE = {str(mhz)[:2]: mhz for mhz in SPEEDS if mhz not in (1066, 2400)} | {"24": 2400, "30": 3000, "40": 4000}


def _ddr_of(mhz: int | None) -> int | None:
    if not mhz:
        return None
    return 3 if mhz <= 1866 else 4 if 2133 <= mhz <= 4400 else 5 if mhz >= 4800 else None


@dataclass
class Part:
    """What a maker's part number says. Titles on eBay and Kleinanzeigen are often little more than that."""
    gb: int | None = None  # whole kit
    sticks: int | None = None
    ddr: int | None = None
    module: str | None = None
    mhz: int | None = None
    ecc: bool = False
    registered: bool = False


def _corsair(m: re.Match) -> Part:  # CMK32GX4M2B3200C16: line, 32 GB kit, DDR4, 2 sticks, 3200; CMSX = SO-DIMM
    line, gb, ddr, n, mhz = m.groups()
    return Part(int(gb), int(n), int(ddr), "sodimm" if line.startswith(("sx", "so")) else "dimm", int(mhz) if mhz else None)


def _gskill(m: re.Match) -> Part:  # F4-3200C16D-32GVK: DDR4, 3200, Dual, 32 GB kit; "-16GRS" = Ripjaws SO-DIMM
    ddr, mhz, n, gb, line = m.groups()
    return Part(int(gb), {"s": 1, "d": 2, "q": 4, "o": 8}[n], int(ddr), "sodimm" if line.startswith("rs") else "dimm", int(mhz))


def _kingston_fury(m: re.Match) -> Part:  # KF432C16BBK2/32, HX424C15FBK2/32: C = DIMM, S = SO-DIMM
    ddr, speed, kind, n, gb = m.groups()
    return Part(int(gb), int(n or 1), int(ddr), "sodimm" if kind == "s" else "dimm", _SPEED_CODE.get(speed))


def _kingston_hyperx(m: re.Match) -> Part:  # KHX16C9T3K2/8X (DDR3), KHX2400C15/16G
    speed, kind, n, gb = m.groups()
    mhz = int(speed) if len(speed) == 4 else _SPEED_CODE.get(speed)
    return Part(int(gb), int(n or 1), _ddr_of(mhz), "sodimm" if kind == "s" else "dimm", mhz)


def _kingston_value(m: re.Match) -> Part:  # KVR26N19S8/16, KCP426NS8/16, KSM24ED8/16ME, KVR24R17D4/32
    speed, kind, n, gb = m.groups()
    mhz = _SPEED_CODE.get(speed[-2:])
    return Part(int(gb), int(n or 1), _ddr_of(mhz), "sodimm" if kind == "s" else "dimm", mhz,
                ecc=kind in "er", registered=kind == "r")


def _crucial(m: re.Match) -> Part:  # CT2K16G4DFD832A: 2x16 GB DDR4 desktop; S = SO-DIMM, R = registered
    n, gb, ddr, kind = m.groups()
    n = int(n or 1)
    return Part(n * int(gb), n, int(ddr), "sodimm" if kind == "s" else "dimm", ecc=kind == "r", registered=kind == "r")


def _ballistix(m: re.Match) -> Part:  # BL2K16G32C16U4B: 2x16 GB, 3200, UDIMM, DDR4
    n, gb, speed, kind, ddr = m.groups()
    n = int(n or 1)
    return Part(n * int(gb), n, int(ddr), "sodimm" if kind == "s" else "dimm", _SPEED_CODE.get(speed))


_SAMSUNG = {"378": ("dimm", False, False), "323": ("dimm", False, False), "471": ("sodimm", False, False),
            "425": ("sodimm", False, False), "391": ("dimm", True, False), "393": ("dimm", True, True),
            "386": ("dimm", True, True), "321": ("dimm", True, True)}


def _samsung(m: re.Match) -> Part:  # M378A2K43CB1: desktop DDR4; M471 = SO-DIMM; M391 = ECC UDIMM; M393/M386 = RDIMM
    family, gen = m.groups()
    module, ecc, registered = _SAMSUNG[family]
    return Part(ddr={"b": 3, "a": 4, "r": 5}[gen], module=module, ecc=ecc, registered=registered)


def _hynix(m: re.Match) -> Part:  # HMA82GU6 = DDR4 UDIMM, HMA81GS6 = SO-DIMM, HMA84GR7 = RDIMM; HMT = DDR3
    gen, kind = m.groups()
    return Part(ddr=4 if gen == "a" else 3, module="sodimm" if kind == "s" else "dimm",
                ecc=kind == "r", registered=kind == "r")


def _micron(m: re.Match) -> Part:  # MTA16ATF2G64AZ = UDIMM, ...64HZ = SO-DIMM, ...72PDZ = RDIMM, ...72LZ = LRDIMM
    width, kind = m.groups()
    return Part(ddr=4, module="sodimm" if kind == "h" else "dimm", ecc=width == "72", registered=kind[0] in "pl")


PARTS = [
    (re.compile(r"\bcm([a-z]{1,4})(\d{1,3})gx([345])m(\d)(?:[a-z](\d{4}))?"), _corsair),
    (re.compile(r"\bf([345])-(\d{4})c\d{2}([sdqo])-(\d{1,3})g([a-z]*)"), _gskill),
    (re.compile(r"\b(?:kf|hx)([345])(\d{2})([cs])\d{2}\w*?(?:k(\d))?/(\d{1,3})"), _kingston_fury),
    (re.compile(r"\bkhx(\d{2}|\d{4})([cs])\d{1,2}\w*?(?:k(\d))?/(\d{1,3})"), _kingston_hyperx),
    (re.compile(r"\bk(?:vr|cp|sm)(\d{2,3})([nser])\w*?(?:k(\d))?/(\d{1,3})"), _kingston_value),
    (re.compile(r"\bct(?:(\d)k)?(\d{1,2})g([345])([dsr])f"), _crucial),
    (re.compile(r"\bbl(?:(\d)k)?(\d{1,2})g(\d{2})c\d{2}([us])([345])"), _ballistix),
    (re.compile(r"\bm(378|471|391|393|386|321|323|425)([abr])\d\w{3,}"), _samsung),
    (re.compile(r"\bhm([at])[0-9a-z]{2}g([usr])\d"), _hynix),
    (re.compile(r"\bmta\d{1,2}a[st]f\w*?g(64|72)(pd|a|h|p|l)z"), _micron),
    # Dell / HP / Lenovo server sticks from Kingston: KTD-PE432/32G, KTH-PL426/16G, KTL-TS426/16G
    (re.compile(r"\bkt[dhl]-(?:pe|pl|ts)\d"), lambda m: Part(ddr=4, module="dimm", ecc=True, registered=True)),
]


def _part(text: str) -> Part | None:
    for rx, decode in PARTS:
        if m := rx.search(text):
            return decode(m)
    return None


def _spaced_variant(m: re.Match) -> str:
    sizes = [int(n) for n in re.findall(r"\d+", m.group(0))]
    if sizes == sorted(sizes) and len(set(sizes)) == len(sizes) and set(sizes) <= set(_STICK_SIZES):
        return f"{sizes[0]}gb"
    return m.group(0)


def _size(title: str) -> tuple[float | None, int]:
    """Total GB and number of sticks, from the title."""
    total = _TOTAL.search(title)
    kits = []
    for m in _KIT.finditer(title):
        g = m.groups()
        if g[0]:
            n, size = int(g[0]), int(g[1])
        elif g[2]:
            size, n = int(g[2]), int(g[3])  # "16GB x2"
        else:
            n, size = sorted(map(int, g[4:6] if g[4] else g[6:8]))  # "(2x16)", "(8x2)": the smaller is the count
        if 1 <= n <= 8 and size in _STICK_SIZES:  # "1x8gb" too
            kits.append((n * size, n))
    if total:
        gb = int(total.group(1) or total.group(2))
        sticks = next((n for t, n in kits if t == gb), kits[0][1] if kits else 1)
        return gb, sticks
    if kits:
        return max(kits)
    # Above 128 GB it's the disk of a laptop that slipped past the machine check.
    sizes = sorted({gb for m in _SIZE.finditer(title) if 0 < (gb := int(m.group(1))) <= 128})
    if not sizes:
        return None, 1
    if _PRICE_FOR_SET.search(title):
        return sizes[-1], 1  # "8gb DDR4 200€ für 4 Stück im Set" listed at 65 €: one stick
    count = _COUNT.search(title)
    n = int(next(g for g in count.groups() if g)) if count else (2 if _PAIR.search(title) else 1)
    # Only "2x Samsung 8GB" clearly means n sticks of that size. "Lot de 2 barrettes 16 Go – Samsung +
    # G.Skill" for 18 € is 2x8 as often as 2x16, so the size counts as the total: a missed deal is
    # better than a false #1.
    leading = bool(count and count.group(1))
    if n > 1 and len(sizes) > 1 and sizes[-1] in (n * s for s in sizes[:-1]):
        return sizes[-1], n  # "Kit de 16 Go - 2 x barrettes 8 Go"
    if len(sizes) > 1:
        # "16gb ddr4 laptop ram 8gb", "hp stream laptop 4gb 64 GB": no telling, so the smaller
        return sizes[0] * (n if leading else 1), n
    if not leading or sizes[-1] not in _STICK_SIZES or n * sizes[-1] > 64:
        # "6x DDR4 SO-DIMM – 28 GB": no stick has 28 GB; "4x G.Skill Aegis 32GB" for 150 €: 4x8, not 4x32
        return sizes[-1], n
    return sizes[-1] * n, n


def _first(pattern: re.Pattern, *texts: str) -> int | None:
    for text in texts:
        m = pattern.search(text)
        if m:
            return int(next(g for g in m.groups() if g))
    return None


def _description_size(d: str) -> tuple[float | None, int]:
    """Size from the description, for titles without one ("G.Skill Trident Z RGB DDR4"). Descriptions also
    name upgrade limits and the machine the sticks came from, so only a kit, a total or one single size counts."""
    d = _VARIANTS.sub(_base_variant, _UPGRADE_LIMIT.sub(" ", d))
    sizes = {int(m.group(1)) for m in _SIZE.finditer(d) if 0 < int(m.group(1)) <= 128}
    if _TOTAL.search(d) or any(_KIT.finditer(d)) or len(sizes) == 1:
        return _size(d)
    return None, 1


def _module(text: str) -> str | None:
    so, dimm, line = bool(SODIMM.search(text)), bool(DIMM.search(text)), bool(DIMM_LINE.search(text))
    if so and not dimm:
        return "sodimm"  # "Ram Laptop G-Skill Ripjaws": the laptop word beats the product line
    if (dimm or line) and not so:
        return "dimm"
    return None


def parse_memory(title: str, description: str = "") -> Memory:
    # "Kingston Fury 8/16/32Gb": the price is for the smallest option
    t = _SPACED_VARIANTS.sub(_spaced_variant, _VARIANTS.sub(_base_variant, title.lower()))
    d = description.lower()
    part = _part(t)
    gb, sticks = _size(t)
    if gb is None and part and part.gb:
        gb, sticks = part.gb, part.sticks or 1
        count = _COUNT.search(t)
        if count and count.group(1) and sticks == 1:  # "4x Kingston KVR16N11/2": four 2GB sticks
            sticks = int(count.group(1))
            gb *= sticks
    elif part and part.sticks and gb == part.gb and not (_KIT.search(t) or _COUNT.search(t) or _PAIR.search(t)):
        sticks = part.sticks  # "G.Skill Trident Z 32GB (F4-3200C16Q-32GTZ)": four 8GB sticks
    if gb is None and d and RAMISH.search(t):  # not "Intel NUC7i5BNK mini pc"
        gb, sticks = _description_size(d)
    part = part or _part(d)
    mem = Memory(gb=gb, sticks=sticks, ddr=_first(_DDR, t, d) or (part and part.ddr))
    mhz = _first(_MHZ, t) or (part and part.mhz) or _first(_MHZ, d)
    if mhz and mhz >= 8000:  # "PC4-21300" is bandwidth in MB/s: 2666 MT/s
        mhz = min(SPEEDS, key=lambda s: abs(s - mhz / 8))
    mem.mhz = mhz
    if mem.ddr is None:
        mem.ddr = _ddr_of(mhz)  # "Ram so-dimm 2x8 GB 3200": each generation has its own speeds
    # A part number is exact; words only hint ("aus meinem Laptop", "RGB")
    mem.module = (part and part.module) or _module(t) or _module(d)
    mem.registered = bool(REGISTERED.search(t) or (part and part.registered)
                          or (SERVER.search(t) and not UNBUFFERED.search(t)))
    # "Samsung HPE ... UDIMM", "ECC UDIMM Server RAM": not registered, but no desktop stick either
    mem.ecc = bool(ECC.search(t) or mem.registered or (part and part.ecc) or SERVER.search(t))
    mem.machine = bool(MACHINE.search(t))
    mem.defect = bool(DEFECT.search(f"{t}\n{d}"))
    mem.offsite = bool(OFFSITE.search(f"{t}\n{d}"))
    return mem


class MemoryScorer:
    def __init__(
        self,
        ddr: int | list[int] | None = 4,
        module: str = "sodimm",  # "sodimm", "dimm" or "any"
        min_gb: float = 0,
        max_gb: float | None = None,
        min_stick_gb: float = 0,  # per stick: 16 = a single 16GB stick or a 2x16GB kit, not 2x8GB
        gb_cap: float = 64,  # GB counted up to this much
        max_sticks: int | None = None,  # free slots in the machine
        min_mhz: int = 0,
        require_known: bool = True,  # reject listings that don't say the generation or module type
        reject: list[str] | None = None,
        shipping_estimate: float = 0.0,
    ):
        self.ddr = {ddr} if isinstance(ddr, int) else set(ddr or [])
        self.module = module
        self.min_gb, self.max_gb, self.gb_cap = min_gb, max_gb, gb_cap
        self.min_stick_gb = min_stick_gb
        self.max_sticks, self.min_mhz = max_sticks, min_mhz
        self.require_known = require_known
        # "ecc" rejects every ECC stick, "registered" only server RDIMMs/LRDIMMs: ECC UDIMMs run in most desktops
        self.reject = set(reject if reject is not None else ["defect", "offsite", "registered", "ecc", "machine", "pickup"])
        self.shipping_estimate = shipping_estimate

    def score(self, listing: Listing) -> Score:
        mem = parse_memory(listing.title, listing.description)
        cost = round(listing.effective_price + listing.shipping_or(self.shipping_estimate), 2)
        summary = mem.summary()

        def rejected(reason: str, needs_details: bool = False) -> Score:
            return Score(0, cost, summary, reject=reason, needs_details=needs_details)

        if "offsite" in self.reject and (reason := payment_reject(listing)):
            return rejected(reason)
        if "pickup" in self.reject and pickup_only(listing):
            return rejected("pickup only")
        for flag in ("defect", "machine", "registered", "ecc"):
            if flag in self.reject and getattr(mem, flag):
                return rejected(flag)
        if mem.gb is None:
            # Worth the description when the title is about RAM: "G.Skill Trident Z RGB DDR4"
            return rejected("size unknown", needs_details=bool(RAMISH.search(listing.title.lower())))
        if self.ddr and mem.ddr is not None and mem.ddr not in self.ddr:
            return rejected(f"ddr{mem.ddr}")
        if self.module != "any" and mem.module is not None and mem.module != self.module:
            return rejected(mem.module)
        if self.require_known and self.ddr and mem.ddr is None:
            return rejected("ddr unknown", needs_details=True)
        if self.require_known and self.module != "any" and mem.module is None:
            return rejected("module unknown", needs_details=True)
        if mem.gb < self.min_gb:
            return rejected(f"below {self.min_gb:g}GB")
        if self.max_gb is not None and mem.gb > self.max_gb:
            return rejected(f"above {self.max_gb:g}GB")
        if self.min_stick_gb and mem.gb / mem.sticks < self.min_stick_gb:
            return rejected(f"sticks below {self.min_stick_gb:g}GB")
        if self.max_sticks and mem.sticks > self.max_sticks:
            return rejected(f"{mem.sticks} sticks")
        if self.min_mhz and mem.mhz and mem.mhz < self.min_mhz:
            return rejected(f"below {self.min_mhz}MHz")
        return Score(points=min(mem.gb, self.gb_cap), cost=cost, summary=summary)
