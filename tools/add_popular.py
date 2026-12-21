"""Tops the roster up with mainstream anime it is missing, old and new.

    python tools/add_popular.py --dry-run
    python tools/add_popular.py

The roster was swept once, with 25 characters a show, and cut to the most
favourited 100,000. That leaves two holes. Shows that aired after the sweep
are not in it at all, and the big shows stop at their 25th character - Blue
Lock's Jin Kiyora is its 30th, so he never made it in.

This walks AniList's most popular anime (all time, plus what is trending
now), takes the first page of every cast, and goes deeper into the casts of
the most popular shows and of every Pokemon series. Anyone already in the
roster, matched on AniList id, is left exactly where they are.

Everyone added carries their real AniList favourites, so their rank and
value are measured popularity, not a guess: the whole pool is re-ranked
through utils.rerank_roster afterwards. Existing claims are untouched because
$import and the boot sync match on name and series, never on rank.

Ages and genders come back in the same queries, so $toggleonlyadults and the
$w/$h split work for the new arrivals without running the other fetchers.

Only stdlib, paced for AniList's 30 requests a minute.
"""
import argparse
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "https://graphql.anilist.co"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data", "characters.json")
AGES = os.path.join(ROOT, "data", "character_ages.json")

CHARACTER_FIELDS = "id name { full } favourites gender age image { large }"

LIST_QUERY = """
query ($page: Int, $sort: [MediaSort], $search: String) {
  Page(page: $page, perPage: 50) {
    pageInfo { hasNextPage }
    media(type: ANIME, sort: $sort, isAdult: false, search: $search) {
      id popularity
      title { romaji english }
      characters(sort: FAVOURITES_DESC, page: 1, perPage: 25) {
        pageInfo { hasNextPage }
        nodes { %s }
      }
    }
  }
}
""" % CHARACTER_FIELDS

# Several shows per request, one alias each. AniList counts every alias
# against its 30-a-minute limit, so this saves round trips rather than
# budget, and the pause after a batch grows with its size.
BATCH = 10


class Client:
    """One AniList connection that respects the rate limit up front."""

    def __init__(self, delay: float):
        self.delay = delay
        self.last = 0.0
        self.cost = 1
        self.requests = 0

    def post(self, query: str, variables=None, attempt: int = 0, cost: int = 1):
        wait = self.delay * self.cost - (time.time() - self.last)
        self.cost = cost
        if wait > 0:
            time.sleep(wait)
        body = json.dumps({"query": query, "variables": variables or {}})
        request = urllib.request.Request(API, data=body.encode(), headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "gachabot-popular/1.0",
        })
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                payload = json.loads(response.read().decode("utf-8"))
            self.last = time.time()
            self.requests += 1
            if "errors" in payload and not payload.get("data"):
                raise RuntimeError(payload["errors"])
            return payload["data"]
        except urllib.error.HTTPError as error:
            self.last = time.time()
            if error.code in (429, 500, 502, 503, 504) and attempt < 6:
                pause = int(error.headers.get("Retry-After") or 0) or 5 * (attempt + 1)
                print(f"    rate limited, waiting {pause}s", flush=True)
                time.sleep(pause)
                return self.post(query, variables, attempt + 1, cost)
            raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            self.last = time.time()
            # A home connection drops out for a minute now and then; that
            # should not throw away twenty minutes of sweep.
            if attempt < 12:
                print(f"    network trouble ({error}), retrying", flush=True)
                time.sleep(min(60, 5 * (attempt + 1)))
                return self.post(query, variables, attempt + 1, cost)
            raise RuntimeError(f"network: {error}") from error


def title_of(media) -> str:
    title = media.get("title") or {}
    return title.get("english") or title.get("romaji") or ""


def list_shows(client, sort, pages, search=None) -> list:
    """Shows in AniList's order, each with the first page of its cast."""
    shows = []
    for page in range(1, pages + 1):
        data = client.post(LIST_QUERY, {"page": page, "sort": [sort],
                                        "search": search})["Page"]
        shows.extend(data["media"])
        if not data["pageInfo"]["hasNextPage"]:
            break
    return shows


def deep_cast(client, wanted) -> dict:
    """More cast pages, as {media id: [characters]}.

    `wanted` is [(media id, last page)]. Pages are fetched in rounds so a
    show whose cast runs out early stops costing requests.
    """
    found = {media_id: [] for media_id, _ in wanted}
    pending = [(media_id, 2, last) for media_id, last in wanted if last >= 2]
    while pending:
        next_round = []
        for start in range(0, len(pending), BATCH):
            chunk = pending[start:start + BATCH]
            query = "{" + " ".join(
                f"m{i}: Media(id: {media_id}) {{ id characters(sort: FAVOURITES_DESC,"
                f" page: {page}, perPage: 25) {{ pageInfo {{ hasNextPage }}"
                f" nodes {{ {CHARACTER_FIELDS} }} }} }}"
                for i, (media_id, page, _) in enumerate(chunk)) + "}"
            data = client.post(query, cost=len(chunk))
            for i, (media_id, page, last) in enumerate(chunk):
                cast = (data.get(f"m{i}") or {}).get("characters") or {}
                nodes = cast.get("nodes") or []
                found[media_id].extend(nodes)
                # Sorted by favourites, so once a page ends on somebody
                # nobody favourited, every later page is nobodies too.
                if (nodes and nodes[-1].get("favourites")
                        and (cast.get("pageInfo") or {}).get("hasNextPage")
                        and page < last):
                    next_round.append((media_id, page + 1, last))
        print(f"    {sum(len(v) for v in found.values()):,} deep cast so far"
              f" ({client.requests} requests)", flush=True)
        pending = next_round
    return found


def is_pokemon(title: str) -> bool:
    folded = title.lower().replace("é", "e")
    return folded.startswith("pokemon") or "pocket monsters" in folded


def write(rows, path):
    tmp = path + ".writing"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("[\n")
        handle.write(",\n".join(
            json.dumps(r, ensure_ascii=False, separators=(",", ":"))
            for r in rows))
        handle.write("\n]\n")
    os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top", type=int, default=3000,
                        help="most popular anime to check (default 3000)")
    parser.add_argument("--trending", type=int, default=300,
                        help="trending anime to check as well (default 300)")
    parser.add_argument("--deep", type=int, default=300,
                        help="how many of the top shows get a deeper cast")
    parser.add_argument("--deep-pages", type=int, default=4,
                        help="cast pages of 25 for those shows (default 4)")
    parser.add_argument("--pokemon-pages", type=int, default=40,
                        help="cast pages for every Pokemon series")
    parser.add_argument("--delay", type=float, default=2.1)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--data", default=DATA)
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    sys.path.insert(0, ROOT)
    import utils  # noqa: E402

    rows = list(utils.iter_roster(args.data))
    known_ids = {r["anilist_id"] for r in rows if r.get("anilist_id")}
    pairs = {(r["name"], r["series"]) for r in rows}
    print(f"Pool holds {len(rows):,} characters\n", flush=True)

    client = Client(args.delay)
    print("  listing shows", flush=True)
    popular = list_shows(client, "POPULARITY_DESC", -(-args.top // 50))
    trending = list_shows(client, "TRENDING_DESC", -(-args.trending // 50))
    pokemon = [m for m in list_shows(client, "POPULARITY_DESC", 6, "Pokemon")
               if is_pokemon(title_of(m))]
    shows = {}
    for media in popular + trending + pokemon:
        shows.setdefault(media["id"], media)
    print(f"  {len(shows):,} shows ({len(pokemon)} Pokemon)", flush=True)

    # Cast pages beyond the first, for the shows people actually know.
    wanted = []
    for media in popular[:args.deep]:
        if media["characters"]["pageInfo"]["hasNextPage"]:
            wanted.append((media["id"], args.deep_pages))
    for media in pokemon:
        if media["characters"]["pageInfo"]["hasNextPage"]:
            wanted.append((media["id"], args.pokemon_pages))
    print(f"  going deeper into {len(wanted)} casts", flush=True)
    deep = deep_cast(client, wanted)

    # A character in several shows is filed under the most popular one,
    # the same rule the original sweep used.
    best = {}
    for media in shows.values():
        title = title_of(media)
        if not title:
            continue
        cast = list(media["characters"]["nodes"])
        # Deep pages are mostly extras; a nobody with no favourites at all
        # would only dilute rolls.
        cast += [c for c in deep.get(media["id"], []) if c.get("favourites")]
        for entry in cast:
            cid = entry["id"]
            if cid in known_ids:
                continue
            if best.get(cid) and best[cid][0] >= (media.get("popularity") or 0):
                continue
            best[cid] = (media.get("popularity") or 0, title, entry)

    added, ages = [], {}
    for _, title, entry in sorted(best.values(),
                                  key=lambda v: -(v[2].get("favourites") or 0)):
        name = (entry.get("name") or {}).get("full")
        image = (entry.get("image") or {}).get("large") or ""
        if not name or not image or "default.jpg" in image:
            continue
        name = " ".join(name.split())
        if (name, title) in pairs:
            continue
        pairs.add((name, title))
        row = {
            "name": name,
            "series": title,
            "image_url": image,
            "likes": 0,
            "favourites": entry.get("favourites") or 0,
            "anilist_id": entry["id"],
            "source": "AniList",
        }
        if entry.get("gender"):
            row["gender"] = entry["gender"]
        if entry.get("age"):
            ages[str(entry["id"])] = entry["age"]
        added.append(row)

    print(f"\n{len(added):,} characters to add ({client.requests} requests)")
    by_series = {}
    for row in added:
        by_series[row["series"]] = by_series.get(row["series"], 0) + 1
    for series, count in sorted(by_series.items(), key=lambda kv: -kv[1])[:40]:
        print(f"   {count:>5,}  {series}")

    rows.extend(added)
    utils.rerank_roster(rows)
    print("\n  most valuable arrivals:")
    for row in sorted(added, key=lambda r: r["claim_rank"])[:25]:
        print(f"   claim #{row['claim_rank']:>6,} like #{row['like_rank']:>6,}"
              f"  {row['base_karuda']:>4}k  {row['name']} ({row['series']})"[:100])

    if args.dry_run:
        print("\nDry run, nothing written.")
        return 0
    write(rows, args.data)
    if ages and os.path.exists(AGES):
        with open(AGES, encoding="utf-8") as handle:
            known_ages = json.load(handle)
        known_ages.update({k: v for k, v in ages.items() if k not in known_ages})
        with open(AGES, "w", encoding="utf-8") as handle:
            json.dump(known_ages, handle, ensure_ascii=False)
    print(f"\nWrote {len(rows):,} characters to {args.data}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
