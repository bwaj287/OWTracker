from __future__ import annotations

import html
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageOps


BASE_DIR = Path(__file__).resolve().parents[1]
OUTPUT_DIR = BASE_DIR / "data" / "official_heroes"
PORTRAIT_DIR = OUTPUT_DIR / "portraits"
CONTACT_SHEET_PATH = OUTPUT_DIR / "contact_sheet.png"
MANIFEST_PATH = OUTPUT_DIR / "manifest.json"

HEROES_URL = "https://overwatch.blizzard.com/en-us/heroes/"
USER_AGENT = "Mozilla/5.0 OWTracker/0.1"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


@dataclass(frozen=True)
class OfficialHero:
    slug: str
    name: str
    role: str
    subrole: str
    stadium: bool
    portrait_url: str
    portrait_file: str


def fetch_text(url: str) -> str:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_bytes(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=30) as response:
        return response.read()


def parse_attr(tag: str, attr: str) -> str:
    match = re.search(rf'{attr}="([^"]*)"', tag)
    if not match:
        return ""
    return html.unescape(match.group(1))


def parse_heroes(page_html: str) -> list[OfficialHero]:
    heroes: list[OfficialHero] = []
    card_pattern = re.compile(
        r'<a class="hero-card"(?P<a_attrs>.*?)>'
        r'.*?'
        r'<blz-image class="heroCardPortrait"(?P<img_attrs>.*?)>'
        r'.*?'
        r'<h2 slot="heading">(?P<name>.*?)</h2>',
        re.DOTALL,
    )

    for match in card_pattern.finditer(page_html):
        a_attrs = match.group("a_attrs")
        img_attrs = match.group("img_attrs")

        slug = parse_attr(a_attrs, "id") or parse_attr(a_attrs, "href").strip("/").split("/")[-1]
        role = parse_attr(a_attrs, "data-role")
        subrole = parse_attr(a_attrs, "data-subrole")
        stadium = parse_attr(a_attrs, "data-stadium").lower() == "true"
        portrait_url = parse_attr(img_attrs, "src")
        name = html.unescape(re.sub(r"<.*?>", "", match.group("name"))).strip()

        if not slug or not name or not portrait_url:
            continue

        portrait_file = f"{slug}.png"
        heroes.append(
            OfficialHero(
                slug=slug,
                name=name,
                role=role,
                subrole=subrole,
                stadium=stadium,
                portrait_url=portrait_url,
                portrait_file=portrait_file,
            )
        )

    heroes.sort(key=lambda hero: hero.name.lower())
    return heroes


def download_portraits(heroes: list[OfficialHero]) -> None:
    PORTRAIT_DIR.mkdir(parents=True, exist_ok=True)

    for hero in heroes:
        output_path = PORTRAIT_DIR / hero.portrait_file
        try:
            content = fetch_bytes(hero.portrait_url)
        except (HTTPError, URLError) as exc:
            print(f"Failed: {hero.name} - {exc}")
            continue

        output_path.write_bytes(content)
        print(f"Saved: {hero.name} -> {output_path}")


def write_manifest(heroes: list[OfficialHero]) -> None:
    manifest = {
        "source": HEROES_URL,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "hero_count": len(heroes),
        "heroes": [asdict(hero) for hero in heroes],
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")


def make_contact_sheet(heroes: list[OfficialHero]) -> None:
    if not heroes:
        return

    thumb_size = (120, 144)
    label_height = 42
    tile_width = 160
    tile_height = thumb_size[1] + label_height
    columns = 8
    rows = (len(heroes) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * tile_width, rows * tile_height), "white")
    draw = ImageDraw.Draw(sheet)

    for index, hero in enumerate(heroes):
        x = (index % columns) * tile_width
        y = (index // columns) * tile_height
        path = PORTRAIT_DIR / hero.portrait_file

        try:
            image = Image.open(path).convert("RGBA")
        except FileNotFoundError:
            continue

        image.thumbnail(thumb_size, Image.Resampling.LANCZOS)
        tile = Image.new("RGBA", thumb_size, (255, 255, 255, 0))
        tile.alpha_composite(image, ((thumb_size[0] - image.width) // 2, thumb_size[1] - image.height))
        tile = ImageOps.contain(tile.convert("RGB"), thumb_size)

        sheet.paste(tile, (x + (tile_width - thumb_size[0]) // 2, y))
        draw.text((x + 8, y + thumb_size[1] + 4), hero.name, fill="black")
        draw.text((x + 8, y + thumb_size[1] + 22), hero.role, fill=(80, 80, 80))

    sheet.save(CONTACT_SHEET_PATH)


def main() -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    page_html = fetch_text(HEROES_URL)
    heroes = parse_heroes(page_html)

    if not heroes:
        raise RuntimeError("No heroes parsed from the official Overwatch heroes page.")

    download_portraits(heroes)
    write_manifest(heroes)
    make_contact_sheet(heroes)

    print(f"Hero count: {len(heroes)}")
    print(f"Manifest: {MANIFEST_PATH}")
    print(f"Contact sheet: {CONTACT_SHEET_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
