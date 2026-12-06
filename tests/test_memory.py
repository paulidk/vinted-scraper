import pytest

from vinted_scraper.models import Listing
from vinted_scraper.scoring import build_scorer
from vinted_scraper.scoring.memory import parse_memory


# Real titles from Vinted and Kleinanzeigen (2026-10-25): total GB, sticks, DDR, module.
@pytest.mark.parametrize("title, gb, sticks, ddr, module", [
    ("(2x16Gb) 32GB DDR4 sodimm", 32, 2, 4, "sodimm"),
    ("32GB (2x16) DDR4 3200 sodimm", 32, 2, 4, "sodimm"),
    ("Kit ram 8GB (2x4GB) Kingston DDR4-2400 so-dimm KVR24S17S6/4", 8, 2, 4, "sodimm"),
    ("Kit ram 8GB (2x4GB) DDR3L-1600 so-dimm Advantech + omaggio 1GB", 8, 2, 3, "sodimm"),
    ("Mémoire Sodimm DDR4 2666 MHz 24 Go", 24, 1, 4, "sodimm"),
    ("💻 Lot de 2 barrettes de RAM SK hynix 8 Go DDR4 2666 MHz", 8, 2, 4, None),  # 2x4 or 2x8: the smaller
    ("Lot de 2 barrettes RAM DDR4 SO-DIMM 16 Go – Samsung + G.Skill", 16, 2, 4, "sodimm"),  # 18 €: 2x8
    ("SK hynix 16gb ddr4 2400mhz laptop ram 8gb", 8, 1, 4, "sodimm"),
    ("hp stream laptop 11 4gb 64 GB", 4, 1, None, "sodimm"),
    ("RAM Kingston 8GB DDR4 so - dimm PC4-2400T per Notebook", 8, 1, 4, "sodimm"),
    ("Samsung RAM 16 GB  DDR 4 (2x8 GB Riegel)", 16, 2, 4, None),
    ("Arbeitsspeicher 16 GB DD4 2133", 16, 1, 4, None),
    ("RAM 16GB ddr4 2133MHZ (8x2)", 16, 2, 4, None),
    ("Kit de 16 Go - 2 x barrettes de RAM DDR4 8 Go 3200 Mhz so-dimm Samsung", 16, 2, 4, "sodimm"),
    ("Ram so-dimm 2x8 GB 3200", 16, 2, 4, "sodimm"),  # DDR4 from the speed
    ("2x 16GB DDR5 5600 sodimm (totale 32GB)", 32, 2, 5, "sodimm"),
    ("Lenovo 16 GB (2x 8GB SO-DIMM) DDR4 3200MHZ", 16, 2, 4, "sodimm"),
    ("2 × 4 GB SK hynix DDR4 RAM 2666 MHz SO-DIMM – 8 GB", 8, 2, 4, "sodimm"),
    ("1x SK hynix 32 GB DDR4 RAM 2666 MHz SO-DIMM – HMAA4GS6AJR8N-VK", 32, 1, 4, "sodimm"),
    ("4x 16GB DDR4 2400 MHz SO-DIMM RAM (16GB gesamt)", 16, 4, 4, "sodimm"),
    ("2x Samsung 8GB DDR4-3200MHz SODIMM Arbeitsspeicher", 16, 2, 4, "sodimm"),
    ("Sodimm RAM 1x8gb ddr4 2667 Samsung", 8, 1, 4, "sodimm"),
    ("Kingston Fury 8/16/32Gb DDR4 SO-DIMM Laptop Arbeitsspeicher", 8, 1, 4, "sodimm"),  # base option
    ("Titel: 6x DDR4 Laptop RAM SO-DIMM – 28 GB – 2666 MHz – Kingston", 28, 6, 4, "sodimm"),
    ("ram sodim 4 go pc3l 12800s hynix", 4, 1, 3, "sodimm"),
    ("Mémoire RAM Crucial 16 Go 2666MHz 288-broches DDR4 (CT16G4DFRA266)", 16, 1, 4, "dimm"),
    ("Corsair Vengeance LPX 16GB (2x8GB) RAM", 16, 2, None, "dimm"),
    ("Kingston 16GB DDR4 DIMM 3200", 16, 1, 4, "dimm"),
    ("Kingston Fury Beast 8gb DDR4   200€ für 4 Stück im Set", 8, 1, 4, "dimm"),  # listed at 65 € = one stick
    ("RAM DDR4 G.Skill Aegis 16GB (2x8GB) 3200MHz CL16", 16, 2, 4, "dimm"),
    ("4x G.Skill Aegis DDR4 RAM 32GB 3200MHz", 32, 4, 4, "dimm"),
    ("2x Corsair Vengeance LPX DDR4 RAM Arbeitsspeicher 16 GB", 32, 2, 4, "dimm"),
    ("Kit ram 16GB Kingston 2x8GB DDR4 3200MHz UDIMM per PC fisso", 16, 2, 4, "dimm"),
    ("Barrette mémoire 8 Go DDR4 pour PC de bureau", 8, 1, 4, "dimm"),
    ("RAM Kingston 8GB DDR4 so dimm PC4-2400T", 8, 1, 4, "sodimm"),
    ("Barrette so-dimm ddr2 Ramaxel", None, 1, 2, "sodimm"),
    # 2026-12-06, from the dimm-ram search
    ("Memorie ram 32gb ddr4 3200mhz per portatili", 32, 1, 4, "sodimm"),
    ("kingston fury impact 32gb ddr4", 32, 1, 4, "sodimm"),
    ("Ram Laptop G-Skill Ripjaws 32GB DDR4L 3200MHz", 32, 1, 4, "sodimm"),  # the laptop beats the product line
    ("2 banchi di ram samsung 32gb / ddr4 / 3200mhz", 32, 2, 4, None),
])
def test_parse_memory(title, gb, sticks, ddr, module):
    mem = parse_memory(title)
    assert (mem.gb, mem.sticks, mem.ddr, mem.module) == (gb, sticks, ddr, module)


def test_speed_from_bandwidth_code():
    assert parse_memory("Samsung 16GB DDR4 SO-DIMM 2Rx8 PC4-21300").mhz == 2666


@pytest.mark.parametrize("title, reject", [
    ("Crucial 16gb ddr4-3200 sodimm cl22 - ram notebook", None),
    ("Ram 4GB DDR4-2133 so-dimm Transcend", "below 16GB"),
    ("Lexar Sodimm 16GB DDR5 Ram 5600MHz", "ddr5"),
    ("Mémoire RAM Crucial 16 Go 2666MHz 288-broches DDR4", "dimm"),
    ("Samsung 16GB DDR4 3200MHz", "module unknown"),
    ("16GB RAM so-dimm", "ddr unknown"),
    ("HPE 8GB P06772-001 DDR4", "registered"),
    ("ram 16 gb ddr4-2666 so-dimm non-ecc per nas synology e portatili", None),
    ("Notebook Lenovo ThinkPad L590 Intel Core i5-8ge. 256GB 16GB DDR4", "machine"),
    ("Acer aspire laptop i5-6300HQ, 8GB DDR4, 1TB HDD", "machine"),
    ("RAM aus ThinkPad ausgebaut 16GB DDR4 SO-DIMM", None),  # a model name alone isn't a machine
    ("4x 16GB DDR4 2400 MHz SO-DIMM RAM", "4 sticks"),
    ("16GB DDR4 SO-DIMM defekt", "defect"),
])
def test_ram_scorer_rejects(title, reject):
    scorer = build_scorer({"type": "ram", "min_gb": 16, "max_sticks": 2})
    score = scorer.score(Listing(id=1, title=title, price=40, currency="EUR", url="https://www.vinted.de/items/1"))
    assert score.reject == reject
    if reject in ("module unknown", "ddr unknown"):
        assert score.needs_details  # the runner fetches the description


@pytest.mark.parametrize("title, reject", [
    ("Crucial 16GB DDR4 SO-DIMM", None),  # next to the 1x16GB already fitted
    ("Samsung 32GB (2x16GB) DDR4 SO-DIMM", None),  # replaces 2x8GB
    ("1x SK hynix 32 GB DDR4 SO-DIMM", None),
    ("16GB (2x8GB) DDR4 SO-DIMM", "sticks below 16GB"),
])
def test_min_stick_size(title, reject):
    scorer = build_scorer({"type": "ram", "min_gb": 16, "min_stick_gb": 16, "max_sticks": 2})
    assert scorer.score(Listing(id=1, title=title, price=40, currency="EUR", url="https://www.vinted.de/items/1")).reject == reject


def test_value_is_gb_per_100_eur_and_description_fills_gaps():
    scorer = build_scorer({"type": "ram", "shipping_estimate": 5})
    listing = Listing(id=1, title="Samsung 16GB DDR4 3200MHz", price=35, currency="EUR",
                      url="https://www.kleinanzeigen.de/s-anzeige/1", description="Aus meinem Laptop ausgebaut.")
    score = scorer.score(listing)
    assert score.reject is None and score.points == 16 and score.value == 40.0  # 16 GB for 40 € incl. shipping
    assert build_scorer({"type": "ram", "ddr": 5}).score(listing).reject == "ddr4"


# Part numbers say what the title doesn't (2026-12-06): total GB, sticks, DDR, module, MHz
@pytest.mark.parametrize("title, gb, sticks, ddr, module, mhz", [
    ("Corsair argb  CMR 16GX4M2C3000C15", None, 1, None, None, None),  # spaced: not a part number
    ("Corsair argb CMR16GX4M2C3000C15", 16, 2, 4, "dimm", 3000),
    ("G.SKILL Trident Z RGB 32GB DDR4-3200 Kit (F4-3200C16Q-32GTZR)", 32, 4, 4, "dimm", 3200),
    ("G.Skill Ripjaws F4-2666C19S-8GRS Speichermodul DDR4 260-pin Laptop", 8, 1, 4, "sodimm", 2666),
    ("Hyperx Fury DDR4 32GB Set HX426C16FB3K2/32", 32, 2, 4, "dimm", 2666),
    ("Kingston FURY Impact KF432S20IBK2/32", 32, 2, 4, "sodimm", 3200),
    ("Kingston HyperX KHX16C9T3K2/8X", 8, 2, 3, "dimm", 1600),
    ("Memoria ram Sodimm Kingston cod. KVR26S19S6/8", 8, 1, 4, "sodimm", 2666),
    ("4x Kingston DDR3 RAM Arbeitsspeicher KVR16N11/2", 8, 4, 3, "dimm", 1600),
    ("32GB RAM DDR4 Crucial Micron PC4 ct4k8g4df8824a", 32, 4, 4, "dimm", None),
    ("Crucial Ballistix BL2K16G32C16U4B", 32, 2, 4, "dimm", 3200),
    ("Samsung M471A4G43MB1-CTD 32GB DDR4 Arbeitsspeicher", 32, 1, 4, "sodimm", None),
    ("mta8atf1g64hz-3g2r1 Ram 8gb DDR4", 8, 1, 4, "sodimm", None),
    ("UDIMM 4 8 16 32 GB DDR4 PC4 2133 Desktop", 4, 1, 4, "dimm", 2133),  # priced for the smallest
    ("32 GB DDR 4 RAm PC RAM 2666v", 32, 1, 4, None, 2666),
    ("32GB DDR4 2400T", 32, 1, 4, None, 2400),
])
def test_part_numbers(title, gb, sticks, ddr, module, mhz):
    mem = parse_memory(title)
    assert (mem.gb, mem.sticks, mem.ddr, mem.module, mem.mhz) == (gb, sticks, ddr, module, mhz)


@pytest.mark.parametrize("title, registered, ecc", [
    ("SK Hynix 32GB DDR4 RAM Arbeitsspeicher HMA84GR7AFR4N", True, True),
    ("SK hynix 32GB DDR4-3200 PC4-3200AA 2Rx8 UDIMM HMAA4GU6AJR8N-XN Desktop RAM", False, False),
    ("HP 32Go (2x16 Go) DDR4-2133 PC4-2133P-R(2Rx4) utile pour serveur HP", True, True),
    ("Micron 32GB DDR4-2400 ECC LRDIMM Server-RAM (MTA36ASF4G72LZ-2G3B1)", True, True),
    ("2x Samsung 16GB RAM M393A2G40EB1-CPB DDR4 PC4 2133MHz", True, True),
    ("Kingston Server Premier 16GB DDR4", True, True),
    ("32GB (2x 16GB) Kingston KSM24ED8/16ME DDR4-2400 PC4-2400T ECC Unbuffered UDIMM", False, True),
    ("2x 16GB (32GB) Lenovo Micron DDR4 ECC UDIMM Server RAM PC4-2666V Homelab", False, True),
    ("ADATA 64GB DDR4 RAM 3200 MHz (Desktop RAM, kein Server RAM)", False, False),
    ("Samsung HPE Arbeitsspeicher UDIMM DDR4 2x 16GB (16GB) 2666MHz PC", False, True),
    ("ram 16 gb ddr4-2666 so-dimm non-ecc per nas synology", False, False),
])
def test_registered_vs_ecc_udimm(title, registered, ecc):
    mem = parse_memory(title)
    assert (mem.registered, mem.ecc) == (registered, ecc)


def test_ecc_udimms_pass_when_only_registered_is_rejected():
    scorer = build_scorer({"type": "ram", "module": "dimm", "min_gb": 32, "reject": ["defect", "registered", "machine"]})

    def reject(title):
        return scorer.score(Listing(id=1, title=title, price=90, currency="EUR", url="https://www.vinted.de/items/1")).reject

    assert reject("2x 16GB DDR4 ECC UDIMM 2666 Kingston KSM26ED8/16ME") is None
    assert reject("2x 16GB DDR4-2666 ECC Registered (RDIMM) Crucial/Micron") == "registered"
    # the default list still rejects every ECC stick
    assert build_scorer({"type": "ram", "module": "dimm"}).score(
        Listing(id=1, title="2x 16GB DDR4 ECC UDIMM 2666", price=90, currency="EUR", url="https://www.vinted.de/items/1")).reject == "ecc"


def test_size_from_the_description_when_the_title_has_none():
    scorer = build_scorer({"type": "ram", "module": "dimm", "min_gb": 16, "require_known": False})
    listing = Listing(id=1, title="G Skill Trident RGB Ram DDR 4", price=60, currency="EUR", url="https://www.vinted.de/items/1")
    score = scorer.score(listing)
    assert score.reject == "size unknown" and score.needs_details  # the runner fetches it
    listing.description = "Ich verkaufe mein DDR 4 16 GB Ram Kit, da ich auf DDR 5 gewechselt habe."
    assert scorer.score(listing).points == 16
    # an upgrade limit is no size, and two different sizes are no telling
    listing.description = "Passt in Boards bis zu 128GB. Lief mit 8GB und 16GB."
    assert scorer.score(listing).reject == "size unknown"
    # a title that isn't about RAM isn't worth a description
    other = Listing(id=2, title="Intel NUC7i5BNK mini pc", price=60, currency="EUR", url="https://www.vinted.de/items/2",
                    description="Mit 16GB RAM")
    assert scorer.score(other).reject == "size unknown" and not scorer.score(other).needs_details
