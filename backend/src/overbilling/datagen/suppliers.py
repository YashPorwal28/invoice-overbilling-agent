"""The fictional suppliers and the shape of each one's contract."""

from dataclasses import dataclass
from typing import Literal

Split = Literal["dev", "heldout"]
# Permanent: reduce and increase (first item), tiers (second item), surcharge.
# Temporary: promo (third item, cheaper), uplift (sixth item, dearer).
Change = Literal["reduce", "increase", "tiers", "surcharge", "promo", "uplift"]


@dataclass(frozen=True)
class Supplier:
    id: str
    name: str
    trade: str
    split: Split
    prefix: str  # of its invoice numbers
    layout: str
    tax_rate: str
    # sku|description|unit|base price. In order: three plain items of which the second is
    # tiered, a tiered small-value item, a capped item, a plain item, and one that only
    # appears where the contract is unclear about it.
    items: tuple[str, ...]
    discount: tuple[str, str] | None  # percent, minimum goods subtotal
    surcharge: tuple[str, str, str]  # name, "percent" or "amount", limit
    freight: tuple[str, str, str]  # mode, limit, free from
    amendments: tuple[tuple[Change, ...], ...]
    unclear: Literal["price", "conflict", "cap", "surcharge"] | None = None


SUPPLIERS = [
    Supplier(
        "SUP-01", "Brindlecroft Packaging Co.", "packaging", "dev", "BPC", "banded", "8.25",
        (
            "PK-CTN-430|Double-wall carton 430x310x250|each|2.35",
            "PK-TAPE-48|Kraft paper tape 48mm|roll|3.10",
            "PK-MAIL-C4|Padded mailer C4|each|0.64",
            "PK-LBL-100|Thermal shipping label 100x150|each|0.0385",
            "PK-WRAP-500|Machine stretch wrap 500mm|roll|14.80",
            "PK-EDGE-35|Card edge protector 35mm|each|0.92",
            "PK-CRT-EXP|Export crate liner|each|18.50",
        ),
        ("3", "1800"), ("fuel surcharge", "percent", "4"), ("flat", "65", ""),
        (("reduce", "surcharge"), ("promo",), ("tiers",)),
    ),
    Supplier(
        "SUP-02", "Quillon Laboratory Supplies", "lab supplies", "dev", "QLS", "sidebar", "0",
        (
            "QL-TIP-200|Filtered pipette tips 200uL, rack of 96|rack|6.40",
            "QL-TUBE-15|Conical tube 15mL, pack of 50|pack|11.25",
            "QL-GLV-NIT|Nitrile examination gloves, box of 100|box|8.90",
            "QL-CAP-2ML|Cryovial 2mL|each|0.2150",
            "QL-ETOH-5L|Ethanol 70% 5L|bottle|27.40",
            "QL-PETRI-90|Petri dish 90mm, sleeve of 20|sleeve|4.75",
            "QL-BUF-CUS|Custom buffer preparation 1L|bottle|46.00",
        ),
        None, ("cold-chain handling", "amount", "38"), ("free_over", "55", "1500"),
        (("reduce",),), "price",
    ),
    Supplier(
        "SUP-03", "Marrowgate Facilities Services", "facilities", "dev", "MFS", "letterhead",
        "7.5",
        (
            "MF-CLN-HR|Scheduled cleaning, operative hour|hour|24.50",
            "MF-SAN-REF|Washroom consumable refill|each|7.80",
            "MF-MAT-EX|Entrance mat exchange|each|12.60",
            "MF-BIN-LIN|Heavy-duty bin liner|each|0.1125",
            "MF-FLR-DEG|Floor degreaser 5L|drum|19.30",
            "MF-WIN-HR|Window cleaning, operative hour|hour|31.00",
            "MF-DEEP-HR|Deep-clean call-out hour|hour|42.00",
        ),
        ("2.5", "2000"), ("environmental levy", "percent", "3"), ("included", "0", ""),
        (("uplift",), ("tiers",)), "conflict",
    ),
    Supplier(
        "SUP-04", "Tessaract IT Hardware", "IT hardware", "dev", "TIH", "twopage", "8.25",
        (
            "TS-DOCK-U4|USB4 desktop dock|each|139.00",
            "TS-CAB-C2M|USB-C cable 2m|each|6.90",
            "TS-KB-TKL|Tenkeyless keyboard|each|48.00",
            "TS-TIE-200|Hook-and-loop cable tie|each|0.1480",
            "TS-SSD-1TB|1TB NVMe solid state drive|each|84.00",
            "TS-MON-ARM|Gas-spring monitor arm|each|57.50",
            "TS-RACK-KIT|Rack fitting kit|each|72.00",
        ),
        None, ("materials surcharge", "percent", "2.5"), ("flat", "45", ""),
        (("increase", "surcharge"),),
    ),
    Supplier(
        "SUP-05", "Pellowe & Finch Catering Supply", "catering", "dev", "PFC", "banded", "0",
        (
            "PF-COF-1KG|Arabica coffee beans 1kg|bag|16.20",
            "PF-CUP-12|12oz double-wall cup, sleeve of 25|sleeve|3.45",
            "PF-TEA-440|Breakfast tea bags, pack of 440|pack|9.85",
            "PF-STIR-BR|Birch stirrer|each|0.0125",
            "PF-OAT-1L|Oat drink 1L|carton|1.68",
            "PF-NAP-2PL|Two-ply napkin, pack of 250|pack|5.20",
            "PF-HAMP-SE|Seasonal staff hamper|each|29.00",
        ),
        ("4", "1600"), ("pallet deposit", "amount", "24"), ("free_over", "48", "1200"),
        (), "cap",
    ),
    Supplier(
        "SUP-06", "Dunmarrow Fasteners Ltd", "fasteners", "dev", "DFL", "sidebar", "8.25",
        (
            "DM-HEX-M10|Hex bolt M10x60 zinc, box of 100|box|21.70",
            "DM-NUT-M10|Nyloc nut M10, box of 200|box|13.40",
            "DM-ANC-12|Sleeve anchor 12mm, box of 50|box|33.80",
            "DM-WSH-M10|Flat washer M10|each|0.0235",
            "DM-ROD-1M|Threaded rod M12 1m|each|4.15",
            "DM-SCR-DW|Drywall screw 38mm, tub of 1000|tub|9.60",
            "DM-SPEC-TI|Titanium special fixing|each|11.90",
        ),
        None, ("hazardous handling", "amount", "32"), ("included", "0", ""),
        (("reduce",), ("uplift",)),
    ),
    Supplier(
        "SUP-07", "Ostlecombe Print Works", "print", "dev", "OPW", "letterhead", "7.5",
        (
            "OC-BRO-A4|A4 folded brochure, pack of 250|pack|74.00",
            "OC-BCD-500|Business cards, box of 500|box|22.50",
            "OC-POS-A1|A1 poster on satin stock|each|8.40",
            "OC-FLY-A5|A5 flyer|each|0.0640",
            "OC-BAN-RU|Roll-up banner 850mm|each|58.00",
            "OC-NCR-A5|A5 duplicate order pad|pad|4.90",
            "OC-PROOF|Press proof set|each|36.00",
        ),
        ("5", "2200"), ("energy surcharge", "percent", "3.5"), ("flat", "40", ""),
        (("tiers", "increase"),), "surcharge",
    ),
    Supplier(
        "SUP-08", "Harrowfen Safety Equipment", "safety equipment", "dev", "HSE", "twopage", "0",
        (
            "HF-HLM-V|Vented safety helmet|each|13.90",
            "HF-HIV-C2|Hi-vis vest class 2|each|4.60",
            "HF-BOOT-S3|S3 safety boot|pair|44.00",
            "HF-PLUG-PR|Disposable ear plug pair|pair|0.0890",
            "HF-HARN-2P|Two-point fall harness|each|62.00",
            "HF-GLV-C5|Cut level C gloves|pair|3.75",
            "HF-RESP-SP|Specialist respirator cartridge|each|17.20",
        ),
        None, ("service call-out charge", "percent", "2"), ("vague", "0", ""),
        (("promo",),),
    ),
    Supplier(
        "SUP-09", "Calloway Vale Office Furnishings", "furniture", "dev", "CVO", "banded",
        "8.25",
        (
            "CV-CHR-TSK|Task chair with lumbar support|each|119.00",
            "CV-DSK-1400|Desk 1400x700|each|146.00",
            "CV-PED-3D|Three-drawer pedestal|each|68.00",
            "CV-GRM-60|Desk grommet 60mm|each|0.8400",
            "CV-SCR-1600|Acoustic desk screen|each|52.00",
            "CV-LCK-KY|Locker replacement key|each|6.30",
            "CV-CUS-JN|Bespoke joinery hour|hour|54.00",
        ),
        None, ("fuel surcharge", "percent", "3"), ("free_over", "85", "2500"),
        (("reduce",), ("surcharge",), ("uplift",)),
    ),
    Supplier(
        "SUP-10", "Ferndale Orchard Water Services", "water coolers", "dev", "FOW", "sidebar",
        "7.5",
        (
            "FO-BTL-19L|Spring water 19L bottle|bottle|7.40",
            "FO-FIL-CT|Inline filter cartridge|each|23.00",
            "FO-SAN-VS|Cooler sanitisation visit|visit|34.00",
            "FO-CUP-7OZ|7oz paper cone cup|each|0.0310",
            "FO-DISP-FS|Floor-standing dispenser rental|month|18.50",
            "FO-DRIP-TR|Replacement drip tray|each|9.20",
            "FO-EVT-BAR|Event water bar hire|day|95.00",
        ),
        ("2", "900"), ("pallet deposit", "amount", "18"), ("included", "0", ""),
        (("tiers",),),
    ),
    Supplier(
        "SUP-11", "Wexcombe Electrical Wholesale", "electrical", "heldout", "WEW", "ruled", "8.25",
        (
            "WX-LED-600|LED panel 600x600|each|27.90",
            "WX-CBL-25|2.5mm twin and earth cable 100m|drum|63.00",
            "WX-SKT-2G|Switched double socket|each|3.85",
            "WX-FERR-15|Bootlace ferrule 1.5mm|each|0.0145",
            "WX-MCB-32|32A circuit breaker|each|7.20",
            "WX-TRNK-3M|Trunking 3m length|length|5.60",
            "WX-PNL-CUS|Custom distribution panel wiring hour|hour|49.00",
        ),
        ("3.5", "1700"), ("copper price supplement", "percent", "3"), ("flat", "58", ""),
        (("reduce",), ("promo",)), "price",
    ),
    Supplier(
        "SUP-12", "Nettlebury Linen and Laundry", "linen", "heldout", "NLL", "statement", "0",
        (
            "NB-SHT-KG|King flat sheet laundering|each|1.45",
            "NB-TWL-BT|Bath towel hire and launder|each|0.98",
            "NB-TUN-ST|Staff tunic laundering|each|2.20",
            "NB-CLO-GL|Glass cloth|each|0.1650",
            "NB-DUV-CV|Duvet cover laundering|each|2.60",
            "NB-BAG-NY|Nylon laundry bag|each|4.30",
            "NB-RSH-HR|Rush finishing hour|hour|27.00",
        ),
        None, ("stain treatment charge", "amount", "29"), ("free_over", "42", "1100"),
        (("tiers",), ("uplift",)),
    ),
    Supplier(
        "SUP-13", "Ironmead Industrial Gases", "industrial gases", "heldout", "IIG", "slip", "7.5",
        (
            "IM-ARG-50|Argon cylinder 50L refill|cylinder|68.00",
            "IM-CO2-34|CO2 cylinder 34kg refill|cylinder|41.00",
            "IM-O2-50|Oxygen cylinder 50L refill|cylinder|52.00",
            "IM-TIP-10|Welding contact tip 1.0mm|each|0.4200",
            "IM-REG-AR|Argon regulator|each|47.00",
            "IM-HOSE-10|Gas hose 10m|each|26.50",
            "IM-MIX-SP|Speciality gas mixture cylinder|cylinder|135.00",
        ),
        ("2", "2100"), ("cylinder safety levy", "percent", "2.5"), ("included", "0", ""),
        (("increase", "surcharge"),), "conflict",
    ),
    Supplier(
        "SUP-14", "Sablewick Grounds Maintenance", "landscaping", "heldout", "SGM", "ruled",
        "8.25",
        (
            "SW-MOW-HR|Grounds mowing operative hour|hour|28.00",
            "SW-BARK-70|Bark mulch 70L|bag|6.75",
            "SW-SALT-25|Rock salt 25kg|bag|7.90",
            "SW-BULB|Spring bulb, planted|each|0.3600",
            "SW-HEDG-HR|Hedge cutting hour|hour|33.00",
            "SW-FERT-20|Lawn feed 20kg|bag|29.00",
            "SW-TREE-HR|Tree surgery hour|hour|64.00",
        ),
        None, ("green waste disposal fee", "percent", "4"), ("vague", "0", ""), (),
    ),
    Supplier(
        "SUP-15", "Larkspindle Medical Consumables", "medical consumables", "heldout", "LMC",
        "statement", "0",
        (
            "LS-DRS-10|Sterile dressing 10x10, box of 50|box|14.30",
            "LS-SAN-1L|Alcohol hand gel 1L|bottle|5.10",
            "LS-MSK-IIR|Type IIR mask, box of 50|box|4.40",
            "LS-SWAB|Sterile swab|each|0.0520",
            "LS-SHARP-7|Sharps container 7L|each|3.95",
            "LS-ROLL-CO|Couch roll|roll|2.85",
            "LS-KIT-CUS|Assembled procedure kit|each|21.00",
        ),
        ("4.5", "1500"), ("sterility assurance fee", "amount", "36"), ("flat", "52", ""),
        (("reduce",), ("tiers",), ("uplift",)), "cap",
    ),
    Supplier(
        "SUP-16", "Coppergill Vehicle Parts", "vehicle parts", "heldout", "CVP", "slip", "7.5",
        (
            "CG-PAD-FR|Front brake pad set|set|31.00",
            "CG-OIL-5W|5W-30 engine oil 20L|drum|72.00",
            "CG-WIP-24|Wiper blade 24in|each|6.20",
            "CG-CLIP-PL|Trim clip|each|0.0760",
            "CG-BAT-95|95Ah battery|each|98.00",
            "CG-BULB-H7|H7 headlamp bulb|each|3.30",
            "CG-RECON-AL|Reconditioned alternator|each|115.00",
        ),
        None, ("core return charge", "amount", "27"), ("free_over", "60", "1400"),
        (("promo",), ("reduce",)), "surcharge",
    ),
]  # fmt: skip
