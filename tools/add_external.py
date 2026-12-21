"""Adds characters AniList does not carry: games and Western animation.

    python tools/add_external.py --source overwatch --dry-run
    python tools/add_external.py --source all

AniList is an anime and manga database. Avatar, Overwatch, Undertale,
Deltarune, Doki Doki Literature Club, Genshin Impact and Fortnite are none
of those, and
searching AniList for them returns only coincidental name matches - "Zuko"
finds Nezuko Kamado. So each franchise's names and art come from its own
public API instead, and the records are marked with where they came from.

One honest caveat. Everyone sourced from AniList carries a real favourites
count, which is what decides their rank and therefore their value. Nothing
here has an equivalent anywhere, so their placement is an editorial judgement
rather than measured popularity. The tiers below state that judgement openly,
and they are calibrated against the shipped roster so a lead lands roughly
where a mid-tier anime lead does rather than anywhere near the top.

Art is linked, never copied - the same arrangement the AniList roster uses.
The images stay on each publisher's or wiki's own servers.
"""
import argparse
import csv
import importlib.util
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data", "characters.json")
MANIFEST = os.path.join(ROOT, "data", "extra_characters.json")

# Calibrated against the 100,000-character roster. These favourites counts
# place a character at about the rank in the comment, which is what sets their
# value. Nothing invented is allowed anywhere near the top of the pool.
LEAD = 746        # about rank 2,000  -> ~136 karuda
SECONDARY = 39    # about rank 15,000 -> ~43 karuda
COSMETIC = 5      # about rank 40,000 -> ~25 karuda, for Fortnite outfits


def fetch(url: str, attempt: int = 0):
    request = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "gachabot-external/1.0",
    })
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        if attempt < 3:
            time.sleep(2 * (attempt + 1))
            return fetch(url, attempt + 1)
        raise RuntimeError(f"{url}: {error}") from error


def usable_image(url: str) -> str:
    """The URL back if it really serves an image, otherwise nothing.

    Having a link is not the same as being able to show it. Fandom returns
    image URLs through its API perfectly happily and then answers 403 to
    anyone fetching them, Discord included - so trusting the API would ship a
    roster of broken embeds. Every link is therefore fetched once and kept
    only if an image comes back.
    """
    if not url or not url.startswith("http"):
        return ""
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; gachabot/1.0)",
        "Accept": "image/*,*/*",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status == 200 and response.headers.get(
                    "Content-Type", "").startswith("image/"):
                return url
    except (urllib.error.URLError, TimeoutError, OSError):
        pass
    return ""


def record(name, series, image_url, favourites, source, gender="",
           images=None):
    row = {
        "name": name,
        "series": series,
        "image_url": image_url,
        "likes": 0,
        "favourites": favourites,
        "source": source,
    }
    # Only set when a source actually knows. Blank means "not recorded",
    # which is what half the AniList roster carries, and those roll under
    # $m rather than $w or $h.
    if gender:
        row["gender"] = gender
    if images:
        row["images"] = images
    return row


# --------------------------------------------------------------------------
# Fandom, for the two sprite games and the visual novel. Its MediaWiki API is
# documented and public; pageimages hands back the page's lead image.
# --------------------------------------------------------------------------

def fandom_image(wiki: str, page: str) -> str:
    url = (f"https://{wiki}.fandom.com/api.php?action=query&format=json"
           f"&prop=pageimages&piprop=original&redirects=1&titles="
           + urllib.parse.quote(page))
    try:
        pages = fetch(url)["query"]["pages"]
    except (RuntimeError, KeyError):
        return ""
    entry = next(iter(pages.values()), {})
    return (entry.get("original") or {}).get("source") or ""


def from_fandom(wiki: str, series: str, leads, rest, source) -> list:
    rows, artless = [], 0
    for names, weight in ((leads, LEAD), (rest, SECONDARY)):
        for name in names:
            image = usable_image(fandom_image(wiki, name))
            if not image:
                artless += 1
            rows.append(record(name, series, image, weight, source))
            time.sleep(0.3)
    if artless:
        print(f"    {artless} of {len(rows)} have no usable art")
    return rows


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

AVATAR_LEADS = ["Aang", "Katara", "Sokka", "Toph Beifong", "Zuko", "Iroh",
                "Azula", "Appa", "Momo"]
AVATAR_REST = ["Suki", "Mai", "Ty Lee", "Ozai", "Zhao", "Yue", "Jet", "Haru",
               "Pakku", "Hakoda", "Bumi", "Long Feng", "Piandao", "Ursa",
               "Kya", "Gyatso", "Teo", "June", "Kanna", "Roku", "Kyoshi",
               "Combustion Man", "Hama", "Jeong Jeong", "Song", "Tui",
               "La", "Wan Shi Tong", "Joo Dee", "Ty Lee"]


def source_avatar() -> list:
    """Avatar: The Last Airbender, via the community Last Airbender API.

    Searching by name returns disambiguation entries too - "Aang" also finds
    "Aang (games)" - so an exact name match is preferred over anything
    parenthesised.
    """
    rows, missing, seen = [], [], set()
    for names, weight in ((AVATAR_LEADS, LEAD), (AVATAR_REST, SECONDARY)):
        for name in names:
            if name in seen:
                continue
            seen.add(name)
            url = ("https://last-airbender-api.fly.dev/api/v1/characters?name="
                   + urllib.parse.quote(name))
            try:
                hits = fetch(url)
            except RuntimeError:
                hits = []
            if isinstance(hits, dict):
                hits = [hits]
            exact = [h for h in hits if (h.get("name") or "") == name]
            best = (exact or hits or [None])[0]
            photo = usable_image((best or {}).get("photoUrl") or "")
            if not photo:
                missing.append(name)
            rows.append(record(name, "Avatar: The Last Airbender",
                               photo, weight, "last-airbender-api"))
            time.sleep(0.3)
    if missing:
        print(f"    {len(missing)} of {len(rows)} have no usable art")
    return rows


OVERWATCH_LEADS = {"Tracer", "D.Va", "Genji", "Mercy", "Reinhardt",
                   "Widowmaker", "Hanzo", "Reaper", "Winston", "Soldier: 76"}


def source_overwatch() -> list:
    """Every Overwatch hero, with Blizzard's own portrait art."""
    rows = []
    for hero in fetch("https://overfast-api.tekrop.fr/heroes"):
        portrait = hero.get("portrait") or ""
        if not portrait.startswith("http"):
            continue
        weight = LEAD if hero["name"] in OVERWATCH_LEADS else SECONDARY
        rows.append(record(hero["name"], "Overwatch", portrait, weight,
                           "overfast-api"))
    return rows


UNDERTALE_LEADS = ["Sans", "Papyrus", "Frisk", "Toriel", "Undyne", "Alphys",
                   "Flowey", "Chara", "Asgore Dreemurr", "Mettaton",
                   "Asriel Dreemurr"]
UNDERTALE_REST = ["Napstablook", "Muffet", "Temmie", "Monster Kid", "Grillby",
                  "Gerson", "Bratty", "Catty", "Burgerpants", "Jerry",
                  "Snowdrake", "Aaron", "Woshua", "Doggo", "Lesser Dog",
                  "Greater Dog", "Dogamy", "Dogaressa", "Mad Dummy", "Glyde",
                  "W. D. Gaster", "Shyren", "Onionsan", "Nice Cream Guy"]

DELTARUNE_LEADS = ["Kris", "Susie", "Ralsei", "Lancer", "Noelle Holiday",
                   "Spamton", "Jevil", "Queen", "King", "Berdly"]
DELTARUNE_REST = ["Seam", "Rouxls Kaard", "Catti", "Hathy", "Clover",
                  "Rudolph Holiday", "Dess Holiday", "Malius", "Tenna",
                  "Sweet Cap'n Cakes", "Werewire", "Elnina", "Mike",
                  "Spamton G. Spamton"]

DDLC_LEADS = ["Monika", "Sayori", "Yuri", "Natsuki"]


def source_undertale() -> list:
    return from_fandom("undertale", "Undertale",
                       UNDERTALE_LEADS, UNDERTALE_REST, "undertale.fandom")


def source_deltarune() -> list:
    return from_fandom("deltarune", "Deltarune",
                       DELTARUNE_LEADS, DELTARUNE_REST, "deltarune.fandom")


def source_ddlc() -> list:
    return from_fandom("doki-doki-literature-club",
                       "Doki Doki Literature Club!",
                       DDLC_LEADS, [], "ddlc.fandom")


# Series Epic tags as licensed. Necessary but nowhere near sufficient: plenty
# of collabs carry no series at all.
FORTNITE_COLLAB_SERIES = {"MARVEL SERIES", "DC SERIES", "Star Wars Series",
                          "Gaming Legends Series", "Icon Series"}

# Licensed sets that carry no series tag, read off the data by hand. "Avatar"
# here is the Last Airbender crossover - the real cast is added separately.
FORTNITE_LICENSED_SETS = {
    "adventure time", "avatar", "balenciaga fit", "celebration of hogwarts",
    "cobra kai", "coachella", "dragon ball", "el chapulín colorado",
    "f1 racers", "family guy", "ghostbusters", "guardians of the globe",
    "jujutsu kaisen", "lego ninjago®", "mighty morphin", "my hero academia",
    "mystery inc.", "nba 75", "nike football", "pirates of the caribbean",
    "stranger things", "the simpsons", "three stripe squad", "tmnt",
    "transformers",
}


def source_fortnite(existing_names) -> list:
    """Epic's own outfits, with the crossovers taken out.

    Three filters, because one is not enough. Epic's own "series" tag catches
    Marvel, DC, Star Wars and the rest, but a great many crossovers carry no
    tag at all - Naruto, Gojo, Eren and Mikasa all sail straight through it.
    So licensed sets are excluded by name as well, and finally any outfit
    whose name already belongs to somebody in the anime roster is dropped:
    almost always that is the crossover skin of that very character, and even
    when it is not, a second Kong in the pool helps nobody.
    """
    data = fetch("https://fortnite-api.com/v2/cosmetics/br")["data"]
    rows, seen = [], set()
    dropped = {"series": 0, "set": 0, "duplicate name": 0, "no art": 0}
    for item in data:
        if (item.get("type") or {}).get("value") != "outfit":
            continue
        name = (item.get("name") or "").strip()
        if not name:
            continue
        if ((item.get("series") or {}).get("value") or "") in FORTNITE_COLLAB_SERIES:
            dropped["series"] += 1
            continue
        if ((item.get("set") or {}).get("value") or "").strip().lower() \
                in FORTNITE_LICENSED_SETS:
            dropped["set"] += 1
            continue
        if name.lower() in existing_names or name.lower() in seen:
            dropped["duplicate name"] += 1
            continue
        images = item.get("images") or {}
        art = images.get("icon") or images.get("featured") or images.get("smallIcon")
        if not art or not str(art).startswith("http"):
            dropped["no art"] += 1
            continue
        art = str(art)
        seen.add(name.lower())
        rows.append(record(name, "Fortnite", art, COSMETIC, "fortnite-api"))
    print("    dropped: " + ", ".join(f"{v:,} {k}" for k, v in dropped.items()))
    return rows


ANILIST = "https://graphql.anilist.co"

VOCALOID_QUERY = """
query ($search: String, $page: Int) {
  Media(search: $search, type: MANGA) {
    characters(sort: FAVOURITES_DESC, perPage: 25, page: $page) {
      pageInfo { hasNextPage }
      nodes { id name { full } favourites image { large } }
    }
  }
}
"""


def source_vocaloid() -> list:
    """The Vocaloids, filed under Vocaloid.

    They are on AniList with real favourites - Miku has 3,634 - but only as
    the cast of a gag manga, and the sweep files everyone under the most
    popular thing they appear in. That left Miku under Zoku Sayonara
    Zetsubou-Sensei, which she is in for one joke. These carry their AniList
    id, so the merge re-files the ones already in the roster rather than
    adding a second copy of them.
    """
    rows, page = [], 1
    while page <= 4:
        body = json.dumps({
            "query": VOCALOID_QUERY,
            "variables": {"search": "Hachune Miku no Nichijou Roipara",
                          "page": page},
        }).encode()
        request = urllib.request.Request(ANILIST, data=body, headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "gachabot-external/1.0",
        })
        with urllib.request.urlopen(request, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
        block = ((payload.get("data") or {}).get("Media") or {}).get(
            "characters") or {}
        for node in block.get("nodes") or []:
            name = (node.get("name") or {}).get("full")
            image = (node.get("image") or {}).get("large") or ""
            if not name or not image or "default.jpg" in image:
                continue
            row = record(name, "Vocaloid", image,
                         node.get("favourites") or 0, "AniList")
            row["anilist_id"] = node["id"]
            rows.append(row)
        if not (block.get("pageInfo") or {}).get("hasNextPage"):
            break
        page += 1
        time.sleep(2.1)
    return rows


# AniList characters players asked for that the favourites sweep missed, by
# AniList id, filed under the series people know them from rather than
# whichever spin-off AniList lists first.
PICKS = {
    217620: "Fate/Grand Order",  # Sitonai
}

PICKS_QUERY = """
query ($ids: [Int]) {
  Page(perPage: 50) {
    characters(id_in: $ids) { id name { full } favourites image { large } }
  }
}
"""


def source_picks() -> list:
    """Hand-picked AniList characters, with their real favourites."""
    body = json.dumps({"query": PICKS_QUERY,
                       "variables": {"ids": list(PICKS)}}).encode()
    request = urllib.request.Request(ANILIST, data=body, headers={
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "gachabot-external/1.0",
    })
    with urllib.request.urlopen(request, timeout=45) as response:
        payload = json.loads(response.read().decode("utf-8"))
    rows = []
    for node in ((payload.get("data") or {}).get("Page") or {}).get(
            "characters") or []:
        name = (node.get("name") or {}).get("full")
        image = (node.get("image") or {}).get("large") or ""
        if not name or not image or "default.jpg" in image:
            continue
        row = record(name, PICKS[node["id"]], image,
                     node.get("favourites") or 0, "AniList")
        row["anilist_id"] = node["id"]
        rows.append(row)
    return rows


DISCO_LEADS = ["Harry Du Bois", "Kim Kitsuragi", "Klaasje", "Cuno",
               "Measurehead", "Evrart Claire", "Joyce Messier"]
DISCO_REST = ["Cunoesse", "Garte", "Sylvie", "Titus Hardie", "Ruby", "Lena",
              "Morell", "Gaston Martin", "Acele", "Siileng", "Soona",
              "Steban", "Ulixes Richaud", "Annette", "Plaisance",
              "Idiot Doom Spiral", "Trant Heidelstam", "Jean Vicquemare",
              "Judit Minot", "Dolores Dei", "Edgar Claire"]

LIMBUS_LEADS = ["Yi Sang", "Faust", "Don Quixote", "Ryōshū", "Meursault",
                "Hong Lu", "Heathcliff", "Ishmael", "Rodion", "Sinclair",
                "Outis", "Gregor", "Dante"]
LIMBUS_REST = ["Vergilius", "Charon", "Mephistopheles", "Sancho",
               "Effie", "Kromer", "Hermann", "Ahab"]


# --------------------------------------------------------------------------
# Genshin Impact. Its community API carries every playable character with
# miHoYo's own art, and states rarity and gender outright, so neither has to
# be guessed at.
# --------------------------------------------------------------------------
GENSHIN_API = "https://genshin.jmp.blue/characters"


def source_genshin() -> list:
    """Every playable Genshin character, with miHoYo's own art.

    Two images each where they exist: the portrait, which is the clean
    render miHoYo publishes, and the gacha splash, which puts them in a
    scene. The card art is skipped on purpose - it has GENSHIN IMPACT
    printed across the top, and a title banner is not a picture of anybody.

    Five stars are leads and four stars are not. That is the game's own
    judgement rather than mine, and it happens to line up with who people
    have heard of.
    """
    slugs = fetch(GENSHIN_API) or []
    rows, splashes = [], 0
    for slug in slugs:
        detail = fetch(f"{GENSHIN_API}/{slug}")
        if not isinstance(detail, dict) or not detail.get("name"):
            continue

        portrait = f"{GENSHIN_API}/{slug}/portrait"
        splash = f"{GENSHIN_API}/{slug}/gacha-splash"
        album = [portrait]
        if reachable(splash):
            album.append(splash)
            splashes += 1

        weight = LEAD if str(detail.get("rarity")) == "5" else SECONDARY
        gender = detail.get("gender") or ""
        rows.append(record(detail["name"], "Genshin Impact", portrait, weight,
                           "genshin.jmp.blue",
                           gender=gender if gender in ("Female", "Male") else "",
                           images=album))
        time.sleep(0.2)

    print(f"    {splashes} of {len(rows)} also have splash art")
    return rows


def reachable(url: str) -> bool:
    """True if the image is really there; a few characters have no splash."""
    request = urllib.request.Request(url, method="HEAD", headers={
        "User-Agent": "gachabot-external/1.0",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def source_discoelysium() -> list:
    return from_fandom("discoelysium", "Disco Elysium",
                       DISCO_LEADS, DISCO_REST, "discoelysium.fandom")


def source_limbuscompany() -> list:
    return from_fandom("limbuscompany", "Limbus Company",
                       LIMBUS_LEADS, LIMBUS_REST, "limbuscompany.fandom")


# --------------------------------------------------------------------------
# Pokemon. AniList only lists the species that had a real part in an anime,
# so the rest come from PokeAPI's published data, with the official artwork.
# PokeAPI's GraphQL endpoint is often down; the CSVs it is built from are
# plain files on GitHub and always there.
# --------------------------------------------------------------------------
POKEAPI_CSV = "https://raw.githubusercontent.com/PokeAPI/pokeapi/master/data/v2/csv/"
POKEMON_ART = ("https://raw.githubusercontent.com/PokeAPI/sprites/master/"
               "sprites/pokemon/other/official-artwork/{}.png")
# The first of each generation's three starter lines; each line is three
# consecutive National Dex numbers.
POKEMON_STARTERS = (1, 4, 7, 152, 155, 158, 252, 255, 258, 387, 390, 393,
                    495, 498, 501, 650, 653, 656, 722, 725, 728, 810, 813,
                    816, 906, 909, 912)


def pokeapi_csv(name: str) -> list:
    request = urllib.request.Request(POKEAPI_CSV + name + ".csv", headers={
        "User-Agent": "gachabot-external/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response:
        text = response.read().decode("utf-8")
    return list(csv.DictReader(io.StringIO(text)))


def source_pokemon(existing_names) -> list:
    """Every Pokemon species, by its English name.

    Anyone already in the roster under that name is skipped: the AniList
    copy carries real favourites, which beats any tier set here. Legendaries,
    mythicals and the starter lines are leads - the ones on the box art and
    the ones everybody picked first - and the rest are secondary.
    """
    english = {row["pokemon_species_id"]: row["name"]
               for row in pokeapi_csv("pokemon_species_names")
               if row["local_language_id"] == "9"}
    starters = {first + step for first in POKEMON_STARTERS for step in range(3)}
    rows, skipped = [], 0
    for species in pokeapi_csv("pokemon_species"):
        number = int(species["id"])
        name = english.get(species["id"])
        if not name:
            continue
        if name.lower() in existing_names:
            skipped += 1
            continue
        lead = (species["is_legendary"] == "1" or species["is_mythical"] == "1"
                or number in starters)
        rows.append(record(name, "Pokémon", POKEMON_ART.format(number),
                           LEAD if lead else SECONDARY, "pokeapi"))
    print(f"    {skipped} already in the roster under that name")
    return rows


SOURCES = {
    "avatar": source_avatar,
    "overwatch": source_overwatch,
    "undertale": source_undertale,
    "deltarune": source_deltarune,
    "ddlc": source_ddlc,
    "fortnite": source_fortnite,
    "vocaloid": source_vocaloid,
    "discoelysium": source_discoelysium,
    "limbuscompany": source_limbuscompany,
    "genshin": source_genshin,
    "pokemon": source_pokemon,
    "picks": source_picks,
}


def load_rerank():
    """Borrow the ranking from add_series so both tools agree exactly."""
    path = os.path.join(ROOT, "tools", "add_series.py")
    spec = importlib.util.spec_from_file_location("add_series", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.rerank


def write_roster(rows, path):
    tmp = path + ".writing"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("[\n")
        handle.write(",\n".join(
            json.dumps(row, ensure_ascii=False, separators=(",", ":"))
            for row in rows))
        handle.write("\n]\n")
    os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default="all",
                        help="one of: " + ", ".join(SOURCES) + ", or all")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--data", default=DATA)
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    wanted = list(SOURCES) if args.source == "all" else args.source.split(",")
    unknown = [s for s in wanted if s not in SOURCES]
    if unknown:
        print(f"Unknown source(s): {', '.join(unknown)}")
        return 1

    sys.path.insert(0, ROOT)
    import utils  # noqa: E402  - needs ROOT on the path first

    rows = list(utils.iter_roster(args.data))
    pairs = {(r["name"], r["series"]) for r in rows}
    names = {r["name"].lower() for r in rows}
    print(f"Pool holds {len(rows):,} characters\n")

    # Anyone already in the roster, by AniList id, so a source can move them
    # rather than adding a second copy under a better series name.
    by_anilist = {r["anilist_id"]: r for r in rows if r.get("anilist_id")}

    added, refiled = [], 0
    for name in wanted:
        print(f"  {name}:")
        fetched = (SOURCES[name](names) if name in ("fortnite", "pokemon")
                   else SOURCES[name]())
        fresh, moved = [], 0
        for row in fetched:
            existing = by_anilist.get(row.get("anilist_id"))
            if existing is not None:
                if existing["series"] != row["series"]:
                    print(f"      re-filing {existing['name']}:"
                          f" {existing['series']} -> {row['series']}")
                    pairs.discard((existing["name"], existing["series"]))
                    existing["series"] = row["series"]
                    pairs.add((existing["name"], existing["series"]))
                    moved += 1
                continue
            if (row["name"], row["series"]) in pairs:
                continue
            pairs.add((row["name"], row["series"]))
            fresh.append(row)
        refiled += moved
        skipped = len(fetched) - len(fresh) - moved
        print(f"    {len(fresh):,} new"
              + (f", {moved:,} re-filed" if moved else "")
              + (f", {skipped:,} already in" if skipped else ""))
        added.extend(fresh)

    if refiled and not added:
        load_rerank()(rows)
        write_roster(rows, args.data)
        print(f"\nRe-filed {refiled} characters in {args.data}")
        return 0

    if not added:
        print("\nNothing new to add.")
        return 0

    by_series = {}
    for row in added:
        by_series[row["series"]] = by_series.get(row["series"], 0) + 1
    print(f"\n{len(added):,} characters to add:")
    for series, count in sorted(by_series.items(), key=lambda kv: -kv[1]):
        print(f"   {count:>5,}  {series}")

    if args.dry_run:
        print("\nDry run, nothing written.")
        return 0

    # A manifest of everything sourced outside AniList, so a full roster
    # re-fetch - which rewrites characters.json from scratch - can put them
    # back rather than losing them.
    manifest = []
    if os.path.exists(MANIFEST):
        manifest = list(utils.iter_roster(MANIFEST))
    known = {(r["name"], r["series"]) for r in manifest}
    manifest.extend(r for r in added if (r["name"], r["series"]) not in known)
    write_roster(manifest, MANIFEST)

    rows.extend(added)
    load_rerank()(rows)
    write_roster(rows, args.data)
    if refiled:
        print(f"  re-filed {refiled} characters already in the roster")

    print(f"\nWrote {len(rows):,} characters to {args.data}")
    print(f"  manifest of non-AniList additions: {len(manifest):,}"
          f" in {MANIFEST}")
    placed = sorted(added, key=lambda r: r["like_rank"])
    print("\n  where they landed:")
    for row in placed[:6]:
        print(f"   #{row['like_rank']:>6,}  {row['base_karuda']:>4} karuda  "
              f"{row['name']} ({row['series']})"[:72])
    print("   ...")
    for row in placed[-3:]:
        print(f"   #{row['like_rank']:>6,}  {row['base_karuda']:>4} karuda  "
              f"{row['name']} ({row['series']})"[:72])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
