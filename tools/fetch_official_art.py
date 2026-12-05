"""Collects solo art of each roster character, for their album.

    python tools/fetch_official_art.py --top 100 --also Iris --out trial.json --tags trial_tags.json --preview trial.html
    python tools/fetch_official_art.py --top 5000
    python tools/fetch_official_art.py --top 5000 --resume

A Danbooru character tag is only used when its parenthetical or most of its
posts name the character's series, by the roster's title or the English and
romaji titles AniList has. Popularity alone is never enough: that is how Fire
Force's Iris got Pokemon's. No match means no extra art, and the AniList
portrait stays.

Episode screenshots come first, then official art, then well liked fan art.
Everything is rated general, solo, free of text and comics; art (not
screenshots) must also be tall like a card.

Output replaces data/character_art.json, keyed name + unit separator + series,
and records each resolved tag in data/character_art_tags.json. --resume trusts
that file, so do not resume from one written by the older, looser matcher.
"""
import argparse
import html
import io
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROSTER = os.path.join(ROOT, "data", "characters.json")
OUT = os.path.join(ROOT, "data", "character_art.json")
TAGS = os.path.join(ROOT, "data", "character_art_tags.json")
KEY_SEP = "\x1f"

API = "https://danbooru.donmai.us"
UA = {"User-Agent": "gachabot-art/2.0 (official roster art for a Discord bot)"}

# Danbooru allows far more than this. A long sweep should still be a quiet one.
DELAY = 0.75
PER_CHARACTER = 20
FETCH = 200
# Same-named tags whose posts are read before giving up.
CANDIDATES = 8

# What fan art has to clear: liked by enough people. All art must be card-shaped.
MIN_FAN_SCORE = 20
MIN_WIDTH, MIN_HEIGHT, TALL = 500, 700, 1.2

ANILIST = "https://graphql.anilist.co"
TITLES_QUERY = """query ($ids: [Int]) { Page(perPage: 50) { characters(id_in: $ids) {
  id media(sort: POPULARITY_DESC, perPage: 10) { nodes { title { romaji english } } } } } }"""

EMBEDDABLE = (".jpg", ".jpeg", ".png", ".gif", ".webp")

# Anything carrying one of these is not "the character, as the show draws
# them": several people, several panels, somebody else's style or outfit,
# unfinished work, or a cover whose title text fills the frame.
REJECT = {
    "comic", "4koma", "multiple_views", "multiple_girls", "multiple_boys",
    "2girls", "3girls", "4girls", "5girls", "6+girls",
    "2boys", "3boys", "4boys", "5boys", "6+boys", "1girl1boy", "group",
    "parody", "crossover", "cosplay", "genderswap", "genderswap_(mtf)",
    "genderswap_(ftm)", "style_parody", "character_sheet", "reference_sheet",
    "sketch", "lineart", "monochrome", "greyscale", "text_focus",
    "cover", "cover_page", "manga_cover", "magazine_cover", "album_cover",
    "novel_cover", "dvd_cover", "game_cover", "copyright_name", "logo",
    "watermark", "sample_watermark", "censored", "scan", "photo_(medium)",
    "real_life", "3d", "pixel_art", "chibi", "variant_set", "collage",
    "ai-generated", "ai-assisted",
}

# A cut-out on white is a product render, not a picture of somebody in their
# own show. It is what the character looks like, which is why it ranked first
# at one point, but it is not what a card wants.
PLAIN = {"white_background", "simple_background", "transparent_background",
         "grey_background", "gradient_background", "no_background"}

# A real place behind them.
SCENE = {"scenery", "outdoors", "indoors", "sky", "tree", "cloud", "window",
         "night", "sunset", "forest", "city", "street", "room", "classroom",
         "building", "water", "grass", "snow", "rain", "blurry_background",
         "depth_of_field", "bokeh"}

# Framed close, the way a shot from an episode is.
CLOSE = {"portrait", "upper_body", "close-up", "cowboy_shot", "face",
         "looking_at_viewer", "profile"}

# Writing across the picture. Rejected outright: an album of event posters
# and title cards was the thing that looked least like the character, even
# when it left somebody with nothing but their main image.
#
# A signature or a date in the corner is not writing across the picture, so
# artist_name and dated stay allowed, and so does promotional_art - most
# official art of anybody is promotional.
TEXTY = {"english_text", "japanese_text", "chinese_text", "korean_text",
         "thai_text", "russian_text", "character_name", "title",
         "happy_birthday", "happy_new_year", "happy_halloween",
         "merry_christmas", "happy_valentine", "translation_request",
         "speech_bubble", "sign", "poster_(object)", "advertisement",
         "fake_screenshot", "subtitled"}

# Two images whose 8x8 thumbnails differ in this few bits are the same image
# re-uploaded - Makima's poster turned up twice as two unrelated posts.
SAME_IMAGE_BITS = 6

def slug(text: str) -> str:
    text = re.sub(r"[^\w\s-]", " ", (text or "").lower())
    return "_".join(text.split())


def name_bases(name: str) -> list:
    parts = [p for p in slug(name).split("_") if p]
    if not parts:
        return []
    forward = "_".join(parts)
    reverse = "_".join(reversed(parts))
    return [forward] if forward == reverse else [forward, reverse]


def title_words(text: str) -> list:
    """A title or copyright tag as comparable words."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"['’]", "", re.sub(r"\([^)]*\)", " ", text))
    return re.findall(r"[^\W_]+", text)


def same_series(tag: str, titles) -> bool:
    """Whole words from the start, never a loose substring: "fire" is not
    "Fire Force". A franchise ("pokemon") covers its longer titles."""
    have = title_words(tag)
    for title in titles:
        want = title_words(title)
        if not have or not want:
            continue
        if "".join(have) == "".join(want):
            return True
        short, long = sorted((have, want), key=len)
        if long[:len(short)] == short and len("".join(short)) >= 4:
            return True
    return False


def anilist_titles(ids: list) -> dict:
    """AniList character id -> every English and romaji title they appear in."""
    out = {}
    for start in range(0, len(ids), 50):
        body = json.dumps({"query": TITLES_QUERY,
                           "variables": {"ids": ids[start:start + 50]}}).encode()
        request = urllib.request.Request(ANILIST, data=body, headers={
            **UA, "Content-Type": "application/json"})
        for attempt in range(5):
            try:
                with urllib.request.urlopen(request, timeout=40) as response:
                    found = json.loads(response.read())["data"]["Page"]["characters"]
                break
            except (OSError, ValueError, KeyError):
                if attempt == 4:  # stop rather than record a false "no art"
                    raise
                time.sleep(15 * (attempt + 1))
        for person in found:
            out[person["id"]] = [t for node in person["media"]["nodes"]
                                 for t in node["title"].values() if t]
        time.sleep(2.1)  # AniList allows about 30 requests a minute
    return out


def get(path: str, tries: int = 4, **query):
    url = f"{API}/{path}?" + urllib.parse.urlencode(query)
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(request, timeout=40) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            if error.code == 429:          # asked to slow down
                time.sleep(10 * (attempt + 1))
                continue
            if error.code >= 500 and attempt < tries - 1:
                time.sleep(2 ** attempt)
                continue
            raise
        except (OSError, json.JSONDecodeError):
            if attempt == tries - 1:
                raise
            time.sleep(2 ** attempt)
        finally:
            time.sleep(DELAY)
    # A failed request is not "no pictures": that once skipped Gojo's real tag.
    raise OSError(f"still rate limited after {tries} tries: {path}")


def aliased(base: str) -> dict:
    """Old tag name -> the one Danbooru renamed it to, for names starting base.

    A renamed tag keeps no posts of its own (yuuki_asuna is asuna_(sao) now),
    and searching it returns posts carrying only the new name, so pick()
    would drop every one of them."""
    found = get("tag_aliases.json", **{
        "search[antecedent_name_matches]": base + "*",
        "search[status]": "active",
        "limit": "200",
    })
    return {a["antecedent_name"]: a["consequent_name"] for a in found or []}


def follow_aliases(tags: list, renamed: dict) -> list:
    """(count, tag) list with every renamed tag swapped for its new name and
    that name's post count. Left as it was, the old names all count 0 and tie,
    which once picked gojou_satoru_(okkotsu_yuuta) over gojou_satoru."""
    targets = sorted({renamed[name] for _count, name in tags if name in renamed})
    counts = {}
    if targets:
        counts = {t["name"]: int(t.get("post_count") or 0) for t in get(
            "tags.json", **{"search[name_comma]": ",".join(targets),
                            "limit": "200"}) or []}
    return [(counts.get(renamed[name], 0), renamed[name]) if name in renamed
            else (count, name) for count, name in tags]


def character_tags(base: str) -> list:
    """(count, tag) for character tags named base or base_(something), under
    their current names."""
    found = get("tags.json", **{
        "search[name_matches]": base + "*",
        "search[category]": "4",
        "search[order]": "count",
        "limit": "200",
    })
    out = []
    for tag in found or []:
        name = tag.get("name", "")
        if name == base or name.startswith(base + "_("):
            if name.endswith(("_(cosplay)", "_(male)", "_(female)")):
                continue
            out.append((int(tag.get("post_count") or 0), name))
    if any(count == 0 for count, _name in out):  # only renamed tags sit at 0
        out = follow_aliases(out, aliased(base))
    return out


def official_posts(tag: str) -> list:
    # rating:g in the search, or the page fills with posts pick() must drop.
    return get("posts.json", tags=f"{tag} official_art rating:g",
               limit=str(FETCH)) or []


def screenshot_posts(tag: str) -> list:
    """Frames lifted from the episodes themselves.

    The best answer to "just photos from the actual anime", and the rarest:
    the whole site holds about fifteen thousand of these across every series
    there is, so two characters in three have none at all.
    """
    return get("posts.json", tags=f"{tag} anime_screenshot rating:g",
               limit=str(FETCH)) or []


def fan_posts(tag: str) -> list:
    """The best liked pictures of them, whoever drew them."""
    return get("posts.json", tags=f"{tag} order:score rating:g",
               limit=str(FETCH)) or []


def named_in_tag(tag: str, titles) -> bool:
    return "(" in tag and same_series(tag[tag.find("(") + 1:tag.rfind(")")], titles)


def confirms(tag: str, posts, titles) -> bool:
    """Does the tag's parenthetical, or at least half the posts, name the series?"""
    if named_in_tag(tag, titles):
        return True
    hits = sum(any(same_series(c, titles)
                   for c in p.get("tag_string_copyright", "").split())
               for p in posts)
    return bool(posts) and hits * 2 >= len(posts)


def fingerprint(url: str):
    """A 64-bit average hash of an image's thumbnail, or None."""
    if not url:
        return None
    try:
        from PIL import Image
        request = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(request, timeout=30) as response:
            image = Image.open(io.BytesIO(response.read()))
            image = image.convert("L").resize((8, 8))
    except Exception:  # noqa: BLE001 - a missing preview only costs the check
        return None
    pixels = list(image.getdata())
    mean = sum(pixels) / len(pixels)
    return sum(1 << i for i, value in enumerate(pixels) if value > mean)


def costume_of(other: str, tag: str) -> bool:
    """asuna_(sao-alo) is yuuki_asuna in another outfit, not a second person."""
    base, paren, _ = other.partition("_(")
    return (bool(paren) and not other.endswith("_(cosplay)")
            and set(base.split("_")) <= set(tag.split("_(")[0].split("_")))


def pick(posts, tag: str, want: int, prints: list, min_score: int = 0,
         tall: bool = True) -> list:
    """The usable images from a page of posts, best first. `prints` carries
    the fingerprints already taken, across all three sources."""
    chosen, taken = [], set()
    scored = []
    for post in posts:
        general = set(post.get("tag_string_general", "").split())
        meta = set(post.get("tag_string_meta", "").split())
        people = post.get("tag_string_character", "").split()
        if post.get("rating") != "g":
            continue
        if "solo" not in general or (general | meta) & (REJECT | TEXTY):
            continue
        # Only this character: a second character tag is a crossover, a
        # duo, or a variant like sakura_miku riding on hatsune_miku.
        if tag not in people or not all(p == tag or costume_of(p, tag)
                                        for p in people):
            continue
        width = int(post.get("image_width") or 0)
        height = int(post.get("image_height") or 0)
        if int(post.get("score") or 0) < min_score:
            continue
        if tall and (width < MIN_WIDTH or height < MIN_HEIGHT
                     or height < width * TALL):
            continue
        if not tall and width < 1000:  # a screenshot is wide, but not tiny
            continue
        url = post.get("large_file_url") or post.get("file_url") or ""
        if not url.lower().endswith(EMBEDDABLE):
            continue
        # A scene with a background and a closer crop beats a cut-out render.
        rank = ((2 if general & SCENE else 0)
                + (1 if general & CLOSE else 0)
                - (2 if general & PLAIN else 0)
                - (1 if "full_body" in general else 0))
        scored.append((rank, int(post.get("score") or 0), post, url))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    for _rank, _score, post, url in scored:
        # Variants of one image are parent and child posts. Keep the first
        # of each family and skip the rest.
        family = post.get("parent_id") or post.get("id")
        if family in taken or post.get("id") in taken:
            continue
        # And the same picture uploaded twice, which no tag records.
        mark = fingerprint(post.get("preview_file_url"))
        if mark is not None and any(
                bin(mark ^ seen).count("1") <= SAME_IMAGE_BITS for seen in prints):
            continue
        taken.update({family, post.get("id")})
        if mark is not None:
            prints.append(mark)
        if url not in chosen:
            chosen.append(url)
        if len(chosen) >= want:
            break
    return chosen


# Set by --only-screenshots: frames from the episodes and nothing else, even
# when that leaves a character with none.
SCREENSHOTS_ONLY = False


def images_for_tag(tag: str, want: int) -> list:
    """Screenshots, then official art, then fan art, until the album is full."""
    prints = []
    found = pick(screenshot_posts(tag), tag, want, prints, tall=False)
    if SCREENSHOTS_ONLY:
        return found
    for source, floor in ((official_posts, 0), (fan_posts, MIN_FAN_SCORE)):
        if len(found) >= want:
            break
        found += [url for url in pick(source(tag), tag, want - len(found),
                                      prints, min_score=floor)
                  if url not in found]
    return found[:want]


def resolve_tag(name: str, titles) -> str:
    """The character tag that is provably this series' one, or ""."""
    candidates = []
    for base in name_bases(name):
        candidates += character_tags(base)
    candidates = sorted(set(candidates), reverse=True)
    for _count, tag in candidates:
        if named_in_tag(tag, titles):
            return tag
    for _count, tag in candidates[:CANDIDATES]:
        if confirms(tag, get("posts.json", tags=tag, limit="100") or [], titles):
            return tag
    # "Anya Forger" is anya_(spy_x_family). A first name alone is only trusted
    # when the tag itself names the series.
    parts = slug(name).split("_")
    if len(parts) > 1:
        for _count, tag in sorted(character_tags(parts[0]), reverse=True):
            if named_in_tag(tag, titles):
                return tag
    return ""


def art_for(name: str, titles, want: int, known_tag: str = "") -> tuple:
    """(urls, tag) for one character. Empty when nothing clean exists."""
    # A tag saved before Danbooru renamed it finds posts that pick() refuses.
    if known_tag:
        known_tag = aliased(known_tag).get(known_tag, known_tag)
    tag = known_tag or resolve_tag(name, titles)
    return (images_for_tag(tag, want) if tag else []), tag


def write_preview(path: str, rows, art, tags, key):
    """One page to judge the albums by eye, bundled frames included."""
    frames = {}
    frames_path = os.path.join(ROOT, "data", "character_frames.json")
    if os.path.exists(frames_path):
        with io.open(frames_path, encoding="utf-8") as handle:
            frames = json.load(handle)
    assets = ("file:///" + os.path.join(ROOT, "assets", "characters")
              .replace(os.sep, "/") + "/")

    def img(url):
        if url.startswith("local:"):
            url = assets + url[len("local:"):]
        return f'<img loading="lazy" src="{html.escape(url)}">'

    out = ['<!doctype html><meta charset="utf-8"><title>Paper album trial</title>'
           '<style>body{background:#15101f;color:#eee;font-family:sans-serif}'
           'img{height:260px;margin:3px;border-radius:6px}</style>'
           '<p>First picture in each row is the current AniList portrait.</p>']
    for row in rows:
        urls = art.get(key(row), [])
        out.append(f'<h3>{html.escape(row["name"])} - '
                   f'{html.escape(row.get("series") or "")} <small>'
                   f'{html.escape(tags.get(key(row)) or "no match")} - '
                   f'{len(urls)} new</small></h3>')
        out.append(img(row.get("image_url") or ""))
        out += [img(url) for url in urls]
        if frames.get(key(row)):
            out.append("<p>Existing episode frames:</p>")
            out += [img(url) for url in frames[key(row)]]
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(out))


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--top", type=int, default=2000)
    parser.add_argument("--per-character", type=int, default=PER_CHARACTER)
    parser.add_argument("--out", default=OUT)
    parser.add_argument("--tags", default=TAGS)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--only-screenshots", action="store_true",
                        help="frames from the episodes and nothing else - no"
                             " official art to fill the gaps")
    parser.add_argument("--refilter", action="store_true",
                        help="keep the tags already resolved and only fetch"
                             " and re-filter their images, which skips two"
                             " lookups per character")
    parser.add_argument("--every", type=int, default=100)
    parser.add_argument("--also", action="append", default=[],
                        help="include every character with exactly this name")
    parser.add_argument("--preview", help="write an HTML page of the albums")
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    global SCREENSHOTS_ONLY
    SCREENSHOTS_ONLY = args.only_screenshots

    sys.path.insert(0, ROOT)
    import utils

    rows = list(utils.iter_roster(ROSTER))
    rows.sort(key=lambda r: r.get("claim_rank") or 10 ** 9)
    rows = rows[:args.top] + [r for r in rows[args.top:] if r["name"] in args.also]

    def key(row):
        return row["name"] + KEY_SEP + (row.get("series") or "")

    art, tags = {}, {}
    if args.resume:
        for path, target in ((args.out, art), (args.tags, tags)):
            if os.path.exists(path):
                with io.open(path, encoding="utf-8") as handle:
                    target.update(json.load(handle))
        # Resume means resume THIS collector. Keys written by the fan-art
        # pass have no entry in the tag file and are fetched again.
        art = {k: v for k, v in art.items() if k in tags}
        print(f"resuming: {len(art):,} characters already done")

    def save():
        for path, data in ((args.out, art), (args.tags, tags)):
            tmp = path + ".tmp"
            with io.open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, ensure_ascii=False)
            os.replace(tmp, path)

    if args.refilter:
        if not tags:
            with io.open(args.tags, encoding="utf-8") as handle:
                tags.update(json.load(handle))
        # Characters whose name matched no tag last time will not match one
        # now either; leave them empty rather than paying for the lookup.
        wanted_keys = {key(r) for r in rows}
        art = {k: [] for k, tag in tags.items()
               if not tag and k in wanted_keys}
        todo = [r for r in rows if tags.get(key(r))]
        print(f"re-filtering {len(todo):,} characters with a known tag")
    else:
        todo = [r for r in rows if key(r) not in art]
    print(f"{len(todo):,} to fetch of {len(rows):,} requested")
    titles = {} if args.refilter else anilist_titles(
        [r["anilist_id"] for r in todo if r.get("anilist_id")])
    started, found, images = time.time(), 0, 0

    for index, row in enumerate(todo, 1):
        try:
            urls, tag = art_for(row["name"],
                                [row.get("series", "")]
                                + titles.get(row.get("anilist_id"), []),
                                args.per_character,
                                known_tag=tags.get(key(row), "")
                                if args.refilter else "")
        except KeyboardInterrupt:
            save()
            print(f"\nstopped; {len(art):,} saved")
            return 130
        except Exception as error:  # noqa: BLE001 - one character must not end a sweep
            # Left unrecorded, so --resume tries this one again.
            print(f"  {row['name']}: failed, {type(error).__name__}: {error}")
        else:
            art[key(row)] = urls
            tags[key(row)] = tag
            if urls:
                found += 1
                images += len(urls)

        if index % args.every == 0 or index == len(todo):
            save()
            rate = index / max(1e-9, time.time() - started)
            left = (len(todo) - index) / max(1e-9, rate)
            print(f"  {index:,}/{len(todo):,} · {found:,} with art ·"
                  f" {images:,} images · {rate * 60:.0f}/min ·"
                  f" {left / 3600:.1f}h left", flush=True)

    save()
    if args.preview:
        write_preview(args.preview, rows, art, tags, key)
    print(f"\n{len(art):,} characters, {sum(1 for v in art.values() if v):,}"
          f" with art, {sum(len(v) for v in art.values()):,} images")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
