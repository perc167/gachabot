"""The tutorial: what the chapters ask for, and what finishing one is worth.

Built the way Mudae's is. A step holds several substeps; they can be done in
any order, and the step is only finished when every one of them is. Finishing
a step pays a reward and opens the next.

Ten main chapters walk through the gacha commands, with totals to reach
("own 20") along the way so a chapter takes real play. The ten Pro tiers after
them are totals only, each harder and better paid than the last.

There used to be twenty smaller chapters; each pair became one so a page
holds a real list of challenges. MERGED_PAIRS is how many pairs that was,
for the one-off move of everyone's progress (db.merge_tutorial_chapters).

Three rules worth stating because they are easy to get wrong:

A command is not credited before you reach its step. A total is: it is read
off what you hold when you get there.

A step pays once per player per server, whatever $resettuto does.

A command that costs something, or needs a second person, only counts when it
actually went through: the command sets `ctx.did` once it has.

`commands` names primary command names; an alias resolves to its primary, so
$w and $waifu and $roll all satisfy the same substep. A substep with no
`commands` rides on its `check`.
"""
import wishes

# reward keys: karuda, item, keys, wish_slot


def _goal(key, title, text, check, needs=(), blocked=None):
    """A total to reach. `needs` and `blocked` say when a server makes it
    impossible, which is the only time $skipsubstep will let it go."""
    return {"key": key, "title": title, "text": text, "commands": set(),
            "check": check, "needs": set(needs), "blocked": blocked}


def _do(key, title, text, *commands):
    return {"key": key, "title": title, "text": text,
            "commands": set(commands)}


def _use(command, title, text):
    """Try one command; the substep is named after it."""
    return _do(command, title, text, command)


def _did(key, title, text, *commands):
    """Like _do, but a refusal ("you can't afford that") does not count."""
    return {**_do(key, title, text, *(commands or (key,))),
            "wants": lambda ctx: getattr(ctx, "did", False)}


def _social(key, title, text):
    """Needs a second player, so a quiet server must not trap anyone."""
    return {**_did(key, title, text), "skippable": True}


def _own(count):
    def capped(db, gid, uid):
        cap = db.get_setting(gid, "max_marriages")
        return bool(cap) and cap < count
    return _goal(f"own{count}", f"OWN {count:,} CHARACTERS",
                 "Claim them with the button under a roll. `{p}mm` shows yours.",
                 lambda db, g, u: db.harem_size(g, u) >= count, blocked=capped)


def _wish(count):
    return _goal(f"wish{count}", f"HAVE {count} WISHES",
                 "`{p}wish <name>` — you get pinged when they roll.",
                 lambda db, g, u: len(db.wishes_of(g, u)) >= count,
                 needs={"wish"},
                 blocked=lambda db, g, u: wishes.capacity(db, g, u) < count)


def _like(count):
    return _goal(f"like{count}", f"LIKE {count} CHARACTERS",
                 "`{p}like <name>` — you do not have to own them.",
                 lambda db, g, u: len(db.likes_of(g, u)) >= count,
                 needs={"like"})


def _note(count):
    return _goal(f"note{count}", f"WRITE {count} NOTES",
                 "`{p}note`, pick one of yours and write something.",
                 lambda db, g, u: len(db.notes_of(g, u)) >= count,
                 needs={"note"})


def _hold(amount):
    return _goal(f"hold{amount}", f"HOLD {amount:,} KARUDA AT ONCE",
                 "`{p}dk`, `{p}vote` and divorces pay. `{p}k` shows what you"
                 " have.",
                 lambda db, g, u: db.get_player(g, u)["karuda"] >= amount)


def _floor(floor):
    return _goal(f"floor{floor}", f"REACH TOWER FLOOR {floor}",
                 "`{p}kt` lists the perks, `{p}ktup <number>` builds a floor.",
                 lambda db, g, u: db.get_player(g, u)["tower_floor"] >= floor,
                 needs={"build"})


def _keyed(count):
    def short(db, gid, uid):
        return db.harem_size(gid, uid) < count
    return _goal(f"keyed{count}", f"KEY {count} CHARACTERS",
                 "`{p}key` and pick one of yours. `{p}keyed` lists them.",
                 lambda db, g, u: len(db.keyed_characters(g, u)) >= count,
                 needs={"key"}, blocked=short)


def _keylevel(level):
    return _goal(f"keylevel{level}", f"RAISE ONE KEY TO LEVEL {level}",
                 "Spend `{p}key` on the same character again. `{p}keyed`"
                 " shows the levels.",
                 lambda db, g, u: any(row["level"] >= level
                                      for row in db.keyed_characters(g, u)),
                 needs={"key"})


def _badges(levels):
    return _goal(f"badges{levels}", f"EARN {levels} BADGE LEVELS",
                 "`{p}buybadge <name>` buys the next level. `{p}badges` shows"
                 " them all.",
                 lambda db, g, u: sum(db.badge_levels(g, u).values()) >= levels,
                 needs={"buybadge"})


def _chapter(title, reward, *substeps):
    return {"title": title, "reward": reward, "substeps": list(substeps)}


STEPS = [
    _chapter(
        "First Claim", {"karuda": 700},
        _do("roll", "ROLL A CHARACTER",
            "Type `{p}w` for a woman or `{p}h` for a man. `{p}m` is either.",
            "roll", "waifu", "husbando", "wa", "wg", "ha", "hg", "ma", "mg"),
        {**_goal("claim", "CLAIM ONE",
                 "Press the **Claim** button under a roll. A character belongs"
                 " to one person per server.",
                 lambda db, g, u: db.harem_size(g, u) >= 1),
         # A fully claimed server may have nobody left for a newcomer.
         "skippable": True},
        _do("harem", "OPEN YOUR HAREM", "Type `{p}mm`.", "harem"),
        _use("tu", "SEE EVERY TIMER", "Type `{p}tu`."),
        _use("mu", "CHECK YOUR CLAIM", "Type `{p}mu` for when you can claim."),
        _use("ru", "CHECK YOUR ROLLS", "Type `{p}ru` for the rolls you have left."),
    ),
    _chapter(
        "Finding Favourites", {"karuda": 1000, "item": "greentea"},
        _use("info", "READ A CARD", "Type `{p}im <name>`."),
        _use("search", "SEARCH THE POOL", "Type `{p}search <name>`."),
        _use("series", "BROWSE A SERIES", "Type `{p}series <series>`."),
        _use("random", "MEET SOMEONE RANDOM", "Type `{p}random`."),
        _wish(3),
        _use("wishlist", "SEE YOUR WISHLIST", "Type `{p}wishlist`."),
        _use("wishedby", "SEE WHO ELSE IS WAITING", "Type `{p}wishedby <name>`."),
        _own(3),
    ),
    _chapter(
        "Likes & Karuda", {"karuda": 1300},
        _like(5),
        _use("likelist", "SEE YOUR LIKES", "Type `{p}likelist`."),
        _use("likepos", "FIND A LIKE RANK", "Type `{p}likepos <name>`."),
        _use("mostliked", "SEE THE MOST LIKED", "Type `{p}mostliked`."),
        _do("dk", "TAKE YOUR DAILY",
            "Type `{p}dk`. Two shards appear and you keep one.", "dk"),
        _do("balance", "CHECK YOUR BALANCE", "Type `{p}k`.", "balance"),
        _use("shards", "LEARN THE SHARDS", "Type `{p}shards`."),
        _use("richest", "SEE THE RICHEST", "Type `{p}richest`."),
        _hold(1000),
    ),
    _chapter(
        "Daily Routine", {"karuda": 1700},
        _use("daily", "BANK A ROLLS RESET", "Type `{p}daily`."),
        _use("us", "USE A ROLLS RESET", "Roll a few, then type `{p}us`."),
        _use("shop", "VISIT THE SHOP", "Type `{p}shop`."),
        _own(5),
        _do("haremlist", "LIST YOUR HAREM", "Type `{p}mml`.", "haremlist"),
        _use("mmr", "SORT BY VALUE", "Type `{p}mmr`."),
        _use("sortmarry", "SET A DEFAULT ORDER", "Type `{p}sortmarry`."),
        _use("findharem", "SEARCH YOUR HAREM", "Type `{p}findharem <name>`."),
        _use("firstmarry", "PICK A SHOWCASE", "Type `{p}firstmarry <name>`."),
    ),
    _chapter(
        "Pictures & Notes", {"karuda": 2000, "wish_slot": 1},
        _use("imagecount", "COUNT THE PICTURES", "Type `{p}imagecount <name>`."),
        _use("imglist", "LIST THE PICTURES", "Type `{p}imglist <name>`."),
        _use("changeimg", "CHOOSE A PICTURE", "Type `{p}c <name> | <number>`."),
        _use("smpos", "FIND THEIR PLACE", "Type `{p}smpos <name>`."),
        _own(8),
        _note(3),
        _use("myalias", "TEACH A NICKNAME",
             "Type `{p}myalias <name> | <nickname>`."),
        _use("myalist", "SEE YOUR NICKNAMES", "Type `{p}myalist`."),
        _use("infomarry", "SEE WHO OWNS SOMEONE", "Type `{p}infomarry <name>`."),
    ),
    _chapter(
        "Series Hunter", {"karuda": 2400, "item": "mixtea"},
        _use("starwish", "STAR A WISH", "Type `{p}starwish <name>`."),
        _use("wishsort", "SORT YOUR WISHES", "Type `{p}wishsort`."),
        _use("findwish", "SEARCH YOUR WISHES", "Type `{p}findwish <name>`."),
        _wish(6), _own(10),
        _use("castof", "STUDY A SERIES", "Type `{p}castof <series>`."),
        _use("unowned", "FIND WHO IS FREE", "Type `{p}unowned <series>`."),
        _use("wishseries", "WISH A SERIES", "Type `{p}wishseries <series>`."),
        _use("findlike", "SEARCH YOUR LIKES", "Type `{p}findlike <name>`."),
        _use("topseries", "SEE TOP SERIES", "Type `{p}topseries`."),
    ),
    _chapter(
        "Tea & Bonds", {"karuda": 2900, "keys": 2},
        _use("tea", "OPEN THE CUPBOARD", "Type `{p}tea`."),
        _did("buytea", "BUY A TEA", "Type `{p}buytea red`, or another kind."),
        _did("drink", "DRINK A TEA",
             "Type a tea you hold, like `{p}redtea`.",
             "greentea", "blacktea", "redtea", "yellowtea", "mixtea"),
        _own(15),
        _did("key", "SPEND A KEY", "Type `{p}key` and pick one of yours."),
        _use("keys", "COUNT YOUR KEYS", "Type `{p}keys`."),
        _use("keyed", "SEE WHO IS KEYED", "Type `{p}keyed`."),
        _goal("soulmate", "NAME A SOULMATE",
              "Type `{p}setsoulmate` and pick one of yours.",
              lambda db, g, u: db.get_player(g, u)["soulmate_id"] != 0,
              needs={"setsoulmate"}),
        _use("soulmate", "VISIT YOUR SOULMATE", "Type `{p}soulmate`.")
        | {"key": "seesoulmate"},
    ),
    _chapter(
        "Games & Friends", {"karuda": 3200},
        _use("quiz", "PLAY THE QUIZ", "Type `{p}quiz`."),
        _did("slots", "SPIN THE SLOTS", "Type `{p}slots`."),
        _use("jankenpon", "ROCK PAPER SCISSORS", "Type `{p}rps rock`."),
        _use("alea", "ROLL A DICE", "Type `{p}alea`."),
        _hold(3000),
        _social("gift", "GIVE A CHARACTER", "Type `{p}gift @someone`."),
        _social("trade", "MAKE A TRADE", "Type `{p}trade @someone`."),
        _social("pay", "SEND KARUDA", "Type `{p}pay @someone <amount>`."),
        _social("duel", "FIGHT A DUEL", "Type `{p}duel @someone`."),
        _use("soulmates", "SEE EVERYONE'S SOULMATES", "Type `{p}soulmates`."),
        _own(20),
    ),
    _chapter(
        "The Tower", {"karuda": 3800, "keys": 1, "wish_slot": 1},
        _did("buyrolls", "BUY ROLLS", "Type `{p}buyrolls`."),
        _did("resetclaim", "RESET YOUR CLAIM",
             "After claiming, type `{p}resetclaim`."),
        _did("wishslot", "BUY A WISH SLOT", "Type `{p}wishslot`."),
        _did("buybadge", "BUY A BADGE", "Type `{p}buybadge paper`."),
        _use("badges", "SEE YOUR BADGES", "Type `{p}badges`."),
        _use("tower", "VISIT THE TOWER", "Type `{p}kt`."),
        _use("towervalue", "PRICE THE FLOORS", "Type `{p}towervalue`."),
        _use("perks", "SEE YOUR PERKS", "Type `{p}perks`."),
        _use("toptower", "SEE THE CLIMBERS", "Type `{p}toptower`."),
        _floor(1), _hold(5000),
    ),
    _chapter(
        "Graduation", {"karuda": 6000, "keys": 2},
        _use("top", "BIGGEST HAREMS", "Type `{p}top`."),
        _use("topvalue", "RICHEST HAREMS", "Type `{p}topvalue`."),
        _use("topclaims", "MOST CLAIMED", "Type `{p}topclaims`."),
        _use("topchars", "BEST IN THE POOL", "Type `{p}topchars`."),
        _use("topwished", "MOST WISHED FOR", "Type `{p}topwished`."),
        _use("serveroverview", "THE SERVER AT A GLANCE",
             "Type `{p}serveroverview`."),
        _use("profile", "YOUR PROFILE", "Type `{p}profile`."),
        _own(30), _floor(2), _note(10), _like(20),
    ),
]

# Everything past this is a Pro tier, which is what $skiptuto skips to.
MAIN_STEPS = len(STEPS)
MERGED_PAIRS = MAIN_STEPS

# Each Pro tier mixes a different handful of goals, so climbing them is not
# the same three totals with bigger numbers. Keys like own75 keep the names
# they had, so progress already made on a tier still counts.
STEPS += [
    _chapter(f"Pro {numeral}", {"karuda": pay, "keys": keys}, *goals)
    for numeral, pay, keys, goals in (
        ("I", 8_000, 2, (_own(50), _floor(3), _like(30), _badges(2))),
        ("II", 12_000, 3, (_own(75), _hold(16_000), _keyed(3), _note(15))),
        ("III", 20_000, 4, (_floor(5), _hold(25_000), _keylevel(3),
                            _like(50))),
        ("IV", 30_000, 6, (_own(160), _floor(7), _badges(6), _note(30))),
        ("V", 45_000, 8, (_own(230), _hold(60_000), _keyed(10),
                          _keylevel(5))),
        ("VI", 70_000, 10, (_floor(11), _hold(100_000), _badges(10),
                            _like(100))),
        ("VII", 115_000, 13, (_own(480), _floor(13), _keyed(20), _note(60))),
        ("VIII", 200_000, 18, (_own(700), _hold(260_000), _badges(16),
                               _like(200))),
        ("IX", 350_000, 26, (_floor(19), _hold(450_000), _badges(22),
                             _keyed(35))),
        ("X", 700_000, 36, (_own(1600), _floor(23), _hold(1_000_000),
                            _badges(28))),
    )
]

TOTAL_STEPS = len(STEPS)
TOTAL_SUBSTEPS = sum(len(step["substeps"]) for step in STEPS)


def step(number: int) -> dict:
    """One step, 1-based."""
    return STEPS[max(1, min(number, TOTAL_STEPS)) - 1]


def substeps_for(number: int) -> list:
    return step(number)["substeps"]


def describe_reward(reward: dict) -> str:
    import config

    parts = []
    if reward.get("karuda"):
        parts.append(f"**{reward['karuda']:,}** {config.CURRENCY}")
    if reward.get("item"):
        parts.append(f"one **{reward['item']}**")
    if reward.get("keys"):
        parts.append(f"**{reward['keys']}** keys")
    if reward.get("wish_slot"):
        parts.append(f"**+{reward['wish_slot']}** wishlist slot")
    return ", ".join(parts) if parts else "nothing but pride"
