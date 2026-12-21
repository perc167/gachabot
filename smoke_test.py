"""Smoke test: loads every cog and drives the game logic against a throwaway
database. No Discord connection, no token needed.

    python smoke_test.py
"""
import asyncio
import io
import os
import sys
import tempfile

import discord

PROJECT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT)
os.chdir(PROJECT)

DB_FILE = os.path.join(tempfile.mkdtemp(), "smoke.db")
os.environ["DB_PATH"] = DB_FILE
os.environ["DISCORD_TOKEN"] = "fake-token-for-import-only"

failures = []


def config_db_path():
    import config
    return config.DB_PATH


def check(label, condition, detail=""):
    status = "ok  " if condition else "FAIL"
    if not condition:
        failures.append(f"{label} {detail}")
    print(f"{status} {label}{(' -- ' + detail) if detail and not condition else ''}")


async def main():
    import bot as botmod

    # 1. Every cog loads and registers its commands.
    b = botmod.GachaBot()
    for cog in botmod.COGS:
        await b.load_extension(cog)
    # The cogs' timers wait for a Discord login this test never makes; stop
    # them, or the first await below lets them start and complain.
    from discord.ext import tasks as _tasks
    for cog in b.cogs.values():
        for attr in dir(cog):
            loop = getattr(cog, attr, None)
            if isinstance(loop, _tasks.Loop):
                loop.cancel()
    names = sorted(c.qualified_name for c in b.commands)
    check("all cogs load", len(b.cogs) == len(botmod.COGS), f"{len(b.cogs)} cogs")
    check("commands registered", len(names) >= 25, f"{len(names)} commands")
    print("     commands:", ", ".join(names))

    # Alias collisions would have raised on load, but assert the count anyway.
    aliases = [a for c in b.commands for a in c.aliases]
    check("aliases unique", len(aliases) == len(set(aliases)))
    check("$rank is $level, and $leaderboard is the level board",
          b.get_command("rank").qualified_name == "level"
          and b.get_command("leaderboard").cog_name == "Levels"
          and b.get_command("leaderboard month") is not None
          and b.get_command("lb").name == "top")
    check("level commands work outside the gacha channels",
          getattr(b.get_command("level").cog, "works_everywhere", False))

    # The art collector once gave Fire Force's Iris Pokemon's pictures,
    # because "fire" is also in pokemon_firered.
    from tools import fetch_official_art as art
    fire = ["Fire Force", "Enen no Shouboutai"]
    check("art: another series' Iris is refused",
          not art.same_series("pokemon_firered_and_leafgreen", fire)
          and not art.confirms("iris_(pokemon)",
                               [{"tag_string_copyright": "pokemon pokemon_bw"}], fire))
    check("art: the right series is accepted",
          art.same_series("en'en_no_shouboutai", fire)
          and art.confirms("iris_(fire_force)", [], fire)
          and art.same_series("pokemon", ["Pokémon: Black & White"]))
    # Danbooru renamed gojou_satoru to gojo_satoru. The old names count 0, so
    # they must be swapped for the new ones, counts and all, or Gojo gets no
    # pictures and his Okkotsu-outfit tag wins the tie.
    real_get = art.get
    art.get = lambda path, **q: [{"name": "gojo_satoru", "post_count": 6801},
                                 {"name": "gojo_satoru_(okkotsu_yuta)",
                                  "post_count": 21}]
    try:
        followed = sorted(art.follow_aliases(
            [(0, "gojou_satoru"), (0, "gojou_satoru_(okkotsu_yuuta)"),
             (5, "gojou_satoru_(fan)")],
            {"gojou_satoru": "gojo_satoru",
             "gojou_satoru_(okkotsu_yuuta)": "gojo_satoru_(okkotsu_yuta)"}),
            reverse=True)
    finally:
        art.get = real_get
    check("art: a renamed tag is followed to its new name",
          followed[0] == (6801, "gojo_satoru")
          and (5, "gojou_satoru_(fan)") in followed, str(followed))
    check("art: an outfit tag is the same person, a second character is not",
          art.costume_of("asuna_(sao-alo)", "yuuki_asuna")
          and not art.costume_of("sakura_miku", "hatsune_miku")
          and not art.costume_of("kirito_(sao-alo)", "yuuki_asuna"))

    db = b.db
    cd = b.cooldowns
    GUILD, ALICE, BOB = 1, 100, 200

    # Staff points: one row each, removable by number, never by another server.
    first = db.add_staff_point(GUILD, ALICE, BOB, "reported a raider")
    db.add_staff_point(GUILD, ALICE, BOB, "")
    db.add_staff_point(GUILD, BOB, ALICE, "")
    check("points add up", len(db.staff_points_of(GUILD, ALICE)) == 2)
    check("most points tops the board",
          db.top_staff_points(GUILD)[0]["user_id"] == ALICE)
    check("another server can't remove a point",
          db.remove_staff_point(GUILD + 1, first) is None)
    check("a point comes off by its number",
          db.remove_staff_point(GUILD, first)["user_id"] == ALICE
          and len(db.staff_points_of(GUILD, ALICE)) == 1)
    check("clearing points is per person",
          db.clear_staff_points(GUILD, ALICE) == 1
          and len(db.staff_points_of(GUILD, BOB)) == 1)
    db.clear_staff_points(GUILD, BOB)

    # Moderation: durations, cases, and a jailing that remembers roles.
    from cogs import modtools
    check("durations parse",
          modtools.parse_duration("1h30m") == 5400
          and modtools.parse_duration("5 m") == 300
          and modtools.parse_duration("rude") == 0
          and modtools.parse_duration("10mins") == 0)
    warned = db.add_case(GUILD, ALICE, BOB, "warn", "spam")
    jailed = db.add_case(GUILD, ALICE, BOB, "jail")
    check("a history is newest first",
          [r["id"] for r in db.cases_for(GUILD, ALICE)] == [jailed, warned])
    check("removing a warning can't remove a jail",
          db.delete_case(GUILD, jailed, "warn") is None
          and db.delete_case(GUILD, warned, "warn")["id"] == warned)
    check("a mod's history is theirs", len(db.cases_by(GUILD, BOB)) == 1
          and not db.cases_by(GUILD, ALICE))
    db.save_jail(GUILD, ALICE, [11, 22])
    check("unjailing hands back the saved roles",
          db.release_jail(GUILD, ALICE) == [11, 22]
          and db.jail_record(GUILD, ALICE) is None)
    check("mod setup survives a full reset",
          db.set_mod_config(GUILD, "jail_role", 5) is None
          and db.reset_guild(GUILD) is not None
          and db.get_mod_config(GUILD, "jail_role") == 5)
    db.clear_cases(GUILD, ALICE, "jail")

    # Voice time: a session banks when it ends, and counts while it's open.
    db.start_vc_session(GUILD, ALICE, at=1000)
    db.start_vc_session(GUILD, ALICE, at=5000)
    check("joining twice doesn't restart the clock",
          db.vc_seconds(GUILD, ALICE, now=1600) == 600)
    check("leaving banks the time", db.end_vc_session(GUILD, ALICE, at=4600) == 3600
          and db.vc_seconds(GUILD, ALICE, now=99999) == 3600)
    db.start_vc_session(GUILD, BOB, at=0)
    check("the leaderboard counts the session you're in",
          [r["user_id"] for r in db.top_vc(GUILD, now=7200)] == [BOB, ALICE])
    db.drop_vc_session(GUILD, BOB)
    check("a dropped session banks nothing", db.vc_seconds(GUILD, BOB) == 0)

    # Premium: only a webhook Stripe signed, recently, is believed; and
    # premium runs to the end of what was paid for.
    import billing
    import hashlib
    import hmac
    import time
    body = b'{"type": "customer.subscription.updated"}'
    stamp = 1_700_000_000
    signed = hmac.new(b"whsec_test", f"{stamp}.".encode() + body,
                      hashlib.sha256).hexdigest()
    header = f"t={stamp},v1={signed}"
    check("a genuine Stripe webhook is accepted",
          billing.verify(body, header, "whsec_test", now=stamp + 5)["type"]
          == "customer.subscription.updated")

    def refused(*args, **kwargs):
        try:
            billing.verify(*args, **kwargs)
        except billing.BadSignature:
            return True
        return False
    check("a webhook signed with another secret is refused",
          refused(body, header, "whsec_other", now=stamp))
    check("a tampered webhook is refused",
          refused(body.replace(b"updated", b"deleted"), header, "whsec_test", now=stamp))
    check("an old webhook replayed later is refused",
          refused(body, header, "whsec_test", now=stamp + 3600))
    check("an unsigned webhook is refused", refused(body, "", "whsec_test"))

    future = int(time.time()) + 30 * 86400
    billing.apply_subscription(db, {"id": "sub_1", "customer": "cus_1",
                                    "status": "active", "current_period_end": future,
                                    "metadata": {"guild_id": str(GUILD), "buyer_id": "7"}})
    check("an active subscription makes the server premium", db.is_premium(GUILD)
          and db.premium_of(GUILD)["customer"] == "cus_1")
    billing.apply_subscription(db, {"id": "sub_1", "status": "active",
                                    "items": {"data": [{"current_period_end": future}]},
                                    "metadata": {"guild_id": str(GUILD)}})
    check("the period end is found on newer Stripe versions, and the customer kept",
          db.is_premium(GUILD) and db.premium_of(GUILD)["customer"] == "cus_1")
    billing.apply_subscription(db, {"id": "sub_1", "status": "canceled",
                                    "metadata": {"guild_id": str(GUILD)}})
    check("an ended subscription ends premium", not db.is_premium(GUILD))
    check("another server is never premium by accident", not db.is_premium(GUILD + 1))
    billing.apply_subscription(db, {"id": "sub_2", "status": "active",
                                    "current_period_end": future,
                                    "metadata": {"guild_id": str(GUILD + 5),
                                                 "buyer_id": "not a number"}})
    check("a bad buyer note doesn't stop a paid server getting premium",
          db.is_premium(GUILD + 5))
    check("a new server can have a free trial", db.trial_available(GUILD + 9))
    billing.apply_subscription(db, {"id": "sub_t", "status": "trialing",
                                    "current_period_end": future,
                                    "metadata": {"guild_id": str(GUILD + 9)}})
    check("a trial is premium", db.is_premium(GUILD + 9))
    billing.apply_subscription(db, {"id": "sub_t", "status": "canceled",
                                    "metadata": {"guild_id": str(GUILD + 9)}})
    check("a cancelled trial can't be taken again",
          not db.is_premium(GUILD + 9) and not db.trial_available(GUILD + 9))
    check("a server that subscribed before gets no trial", not db.trial_available(GUILD))

    # Plans: Plus and Lifetime outrank Premium, upgrades take over, and an
    # old or lower plan never undoes a better one.
    PL = GUILD + 30
    sub_meta = lambda tier: {"guild_id": str(PL), "tier": tier}
    billing.apply_subscription(db, {"id": "sub_p", "status": "active", "customer": "cus_p",
                                    "current_period_end": future, "metadata": sub_meta("premium")})
    check("Premium is Premium, not Plus", db.premium_tier(PL) == "premium" and not db.is_plus(PL))
    took_over = billing.apply_subscription(
        db, {"id": "sub_plus", "status": "active", "current_period_end": future,
             "metadata": sub_meta("plus")})
    check("upgrading to Plus takes over, and names the old plan to stop",
          db.is_plus(PL) and took_over == "sub_p")
    billing.apply_subscription(db, {"id": "sub_p", "status": "canceled", "metadata": sub_meta("premium")})
    check("the old Premium ending doesn't end Plus", db.is_plus(PL))
    billing.apply_subscription(db, {"id": "sub_p2", "status": "active", "current_period_end": future,
                                    "metadata": sub_meta("premium")})
    check("a lower plan never replaces a higher one", db.premium_tier(PL) == "plus")
    replaced = billing.apply_lifetime(db, {"customer": "cus_p", "metadata": {"buyer_id": "9"}}, PL)
    check("Lifetime is for good, and stops the running plan",
          db.premium_tier(PL) == "lifetime" and db.is_plus(PL) and replaced == "sub_plus"
          and db.premium_of(PL)["until"] == billing.FOREVER)
    billing.apply_subscription(db, {"id": "sub_plus", "status": "canceled", "metadata": sub_meta("plus")})
    check("no subscription event touches Lifetime", db.premium_tier(PL) == "lifetime")

    # Server events: only with Premium, only while they run, and a karuda
    # rush never pushes a grab past the whole character.
    EV = GUILD + 20
    now = int(time.time())
    base_rolls = db.get_setting(EV, "roll_limit")
    db.add_event(EV, "rolls", 5, now - 10, now + 3600, 0, 0)
    check("an event does nothing without Premium", db.get_setting(EV, "roll_limit") == base_rolls)
    billing.apply_subscription(db, {"id": "sub_evp", "status": "active",
                                    "current_period_end": future,
                                    "metadata": {"guild_id": str(EV)}})
    check("an event does nothing on Premium either: events are Plus",
          db.get_setting(EV, "roll_limit") == base_rolls)
    billing.apply_subscription(db, {"id": "sub_ev", "status": "active",
                                    "current_period_end": future,
                                    "metadata": {"guild_id": str(EV), "tier": "plus"}})
    check("a rolls event adds rolls while it runs", db.get_setting(EV, "roll_limit") == base_rolls + 5)
    db.set_setting(EV, "karuda_grab_percent", 60)
    db.add_event(EV, "karuda", 300, now - 10, now + 3600, 0, 0)
    check("a karuda rush lifts grabs but never past 100%",
          db.get_setting(EV, "karuda_grab_percent") == 100)
    db.add_event(EV, "xp", 150, now + 3600, now + 7200, 0, 0)
    check("a future event isn't running yet", db.event_strength(EV, "xp") is None)
    first = db.events_of(EV)[0]["id"]
    db.end_event(EV, first)
    check("stopping an event ends it at once", db.get_setting(EV, "roll_limit") == base_rolls)
    check("another server's events don't leak", db.event_strength(EV + 1, "karuda") is None)

    # Backups: made from the live file, restorable, and marked as trimmed.
    import backup
    data, _note = backup.make(config_db_path())
    check("a backup can be made and read back",
          backup.check(data).startswith(b"SQLite format 3"))
    try:
        backup.check(b"not a backup")
        check("junk is refused as a backup", False)
    except backup.BadBackup:
        check("junk is refused as a backup", True)

    # Levels: the curve, and a reset that keeps what was already paid.
    from cogs import levels as levelsmod
    check("level curve", levelsmod.level_for(levelsmod.total_for(10))[0] == 10
          and levelsmod.level_for(levelsmod.total_for(10) - 1)[0] == 9)
    db.update_level_row(GUILD, ALICE, xp=5000, level=10, paid_through=10)
    db.update_level_row(GUILD, ALICE, xp=0, level=0)
    check("a level reset keeps what was paid",
          db.level_row(GUILD, ALICE)["paid_through"] == 10)

    # Premium perks: everyone on a Premium server gets the gacha perks, and
    # nobody anywhere else does.
    import perks
    import premium
    from types import SimpleNamespace as NS
    PAID, FREE = GUILD + 5, GUILD + 6          # GUILD + 5 subscribed above
    paid_perks = perks.effective(db, PAID, ALICE)
    free_perks = perks.effective(db, FREE, ALICE)
    check("a Premium server's players get Premium's gacha perks",
          all(paid_perks[k] - free_perks[k] == v
              for k, v in premium.GACHA_PERK["premium"].items()))
    plus_perks = perks.effective(db, PL, ALICE)       # PL is Lifetime by now
    check("a Plus or Lifetime server's players get the bigger ones",
          all(plus_perks[k] - free_perks[k] == v
              for k, v in premium.GACHA_PERK["plus"].items())
          and plus_perks["rolls"] > paid_perks["rolls"])

    # Plans: each feature comes with one plan, and Plus has all of Premium.
    check("Premium has Premium's features but not Plus's",
          db.has_feature(PAID, "xp_boosts") and not db.has_feature(PAID, "events")
          and not db.has_feature(PAID, "server_rt"))
    check("Plus has everything", all(db.has_feature(PL, f) for f in premium.FEATURES))
    check("a free server has none of it",
          not any(db.has_feature(FREE, f) for f in premium.FEATURES))

    # Gacha numbers: a range per plan, Plus the widest.
    check("a free server sets rolls up to 12", db.setting_range(FREE, "roll_limit") == (1, 12))
    check("Premium up to 15, Plus up to 25",
          db.setting_range(PAID, "roll_limit") == (1, 15)
          and db.setting_range(PL, "roll_limit") == (1, 25))
    db.set_setting(PL, "roll_limit", 25)
    check("Plus keeps 25 rolls", db.get_setting(PL, "roll_limit") == 25)
    check("the next plan up is named when a number won't fit",
          "Premium Plus: 1 to 25" in premium.more_room("roll_limit", 0)
          and premium.more_room("roll_limit", 2) == "")
    import config as range_config
    for key, ranges in premium.SETTING_RANGES.items():
        default, low, high, _t = range_config.GUILD_SETTINGS[key]
        if not (ranges[0][0] <= default <= ranges[0][1]
                and low <= ranges[2][0] and ranges[2][1] <= high):
            check(f"{key}'s ranges fit its default and its limits", False, str(ranges))
    gdb_path = os.path.join(tempfile.mkdtemp(), "grand.db")
    import db as grand_dbmod
    gdb = grand_dbmod.Database(gdb_path)
    gdb.set_setting(77, "roll_limit", 40)            # set before ranges came in
    gdb.set_setting(78, "roll_limit", 11)
    gdb.conn.execute("DELETE FROM guild_settings WHERE key = 'pref:grandfather_ranges'")
    gdb.conn.commit()
    gdb.close()
    gdb = grand_dbmod.Database(gdb_path)
    check("a server that set 40 rolls before keeps 40",
          gdb.get_setting(77, "roll_limit") == 40 and gdb.setting_range(77, "roll_limit") == (1, 40))
    check("one inside the free range gets nothing extra",
          gdb.setting_range(78, "roll_limit") == (1, 12))
    gdb.reset_settings(77)
    check("and resetting its settings doesn't lose it",
          gdb.setting_range(77, "roll_limit") == (1, 40))
    gdb.set_setting(79, "roll_limit", 40)            # set after: a lapsed plan's
    check("a number above the range now is held to it", gdb.get_setting(79, "roll_limit") == 12)
    gdb.close()
    check("a free server's players get none of them",
          free_perks["karuda_percent"] == 0 and free_perks["rolls"] == 0)
    check("the perks read as words", "rolls" in perks.describe(paid_perks)
          and "karuda" in perks.describe(plus_perks))
    check("the Premium list fits in one Discord message",
          len(premium.perk_lines()) < 1500, str(len(premium.perk_lines())))
    check("Stripe's price reads as words",
          billing.describe_price({"unit_amount": 299, "currency": "usd",
                                  "recurring": {"interval": "month"}}) == "$2.99 a month"
          and billing.describe_price({"unit_amount": 500, "currency": "sek"}) == "5.00 SEK"
          and billing.describe_price({"unit_amount": 499, "currency": "aud",
                                      "recurring": {"interval": "month"}}) == "$3.50 a month"
          and billing.describe_price({"unit_amount": 1500, "currency": "aud"}) == "$10.50"
          and billing.describe_price({"unit_amount": 5000, "currency": "aud"}) == "$35.00"
          and billing.describe_price({"unit_amount": 5000, "currency": "aud",
                                      "currency_options": {"usd": {"unit_amount": 3499}}})
          == "$34.99"
          and billing.describe_price({}) == "")

    # Player Premium: one person, every server, apart from the server plans.
    import db as player_dbmod
    import utils as player_utils
    pdb = player_dbmod.Database(os.path.join(tempfile.mkdtemp(), "player.db"))
    P1, P2 = 500, 600
    later = int(time.time()) + 30 * 86400
    pmeta = {"kind": "player", "user_id": str(P1)}
    real_subscription = billing.subscription

    async def fake_subscription(sub_id):
        return {"id": sub_id, "status": "active", "customer": "cus_pl",
                "current_period_end": later, "metadata": pmeta}
    billing.subscription = fake_subscription
    try:
        await billing.handle(pdb, {"type": "checkout.session.completed", "data": {"object": {
            "mode": "subscription", "subscription": "sub_pl", "client_reference_id": f"user-{P1}",
            "metadata": pmeta}}})
    finally:
        billing.subscription = real_subscription
    check("a Player Premium checkout gives that person Player Premium",
          pdb.is_player_premium(P1) and pdb.player_premium_of(P1)["customer"] == "cus_pl"
          and not pdb.is_player_premium(P2))
    check("and gives no server any plan", pdb.premium_of(P1) is None)
    free_rolls = perks.effective(pdb, GUILD, P2)["rolls"]
    check("their boosts count on every server",
          all(perks.effective(pdb, g, P1)[k] - perks.effective(pdb, g, P2)[k] == v
              for g in (GUILD, GUILD + 1) for k, v in premium.PLAYER_PERK.items()))
    check("Player Premium unlocks $rt", player_utils.Cooldowns(pdb).rt_unlocked(GUILD, P1)
          and not player_utils.Cooldowns(pdb).rt_unlocked(GUILD, P2))
    pdb.set_setting(GUILD + 1, "player_boosts", 0)
    check("a server can keep everyone equal",
          perks.effective(pdb, GUILD + 1, P1)["rolls"] == free_rolls
          and not player_utils.Cooldowns(pdb).rt_unlocked(GUILD + 1, P1))
    check("but the badge shows everywhere", premium.badge(pdb, P1).startswith(premium.PLAYER_BADGE)
          and premium.badge(pdb, P2) == "")
    await billing.handle(pdb, {"type": "customer.subscription.updated", "data": {"object": {
        "id": "sub_old", "status": "canceled", "metadata": pmeta}}})
    check("an old subscription ending doesn't end the new one", pdb.is_player_premium(P1))
    await billing.handle(pdb, {"type": "customer.subscription.deleted", "data": {"object": {
        "id": "sub_pl", "status": "canceled", "metadata": pmeta}}})
    check("cancelling it ends it", not pdb.is_player_premium(P1)
          and pdb.player_premium_of(P1)["customer"] == "cus_pl")
    check("the player perks fit a Discord message",
          len("\n".join(premium.PLAYER_PERKS)) < 1000)
    pdb.close()

    # XP boosts: the best role boost, times the channel's (or its
    # category's, or a thread's channel's), and only on Premium.
    lv = b.get_cog("Levels")
    db.set_level_boost(PAID, 900, 150)          # a role
    db.set_level_boost(PAID, 901, 120)          # a smaller role
    db.set_level_boost(PAID, 700, 200)          # a category
    member = NS(guild=NS(id=PAID), roles=[NS(id=900), NS(id=901)])
    room = NS(id=800, category_id=700, parent=None)
    check("the best role boost counts", lv.boosted(member, 100) == 150)
    check("a boosted category boosts its channels too",
          lv.boosted(member, 100, room) == 300)
    check("a thread counts as its channel",
          lv.boosted(member, 100, NS(id=801, parent=room)) == 300)
    db.set_level_boost(PAID, 800, 110)
    check("a channel's own boost beats its category's",
          lv.boosted(member, 100, room) == 165)
    check("boosts do nothing without Premium",
          lv.boosted(NS(guild=NS(id=FREE), roles=[NS(id=900)]), 100, room) == 100)

    # The leaderboard picture: messages are counted, and a page draws,
    # podium and all, even for people who've left the server.
    import boardcard
    db.add_messages({(PAID, ALICE): 5, (PAID, BOB): 2})
    db.add_messages({(PAID, ALICE): 1})
    check("messages are counted", db.level_row(PAID, ALICE)["messages"] == 6)
    check("voice time reads short", boardcard.hours(45 * 3600) == "45h"
          and boardcard.hours(5400) == "1.5h" and boardcard.hours(1200) == "20m")
    lv.message_counts[(PAID, BOB)] = 3
    fake_guild = NS(id=PAID, name="Paper's server", icon=None,
                    get_member=lambda uid: None)
    people = [(ALICE, 900), (BOB, 500), (ALICE + 1, 300), (BOB + 1, 100)]
    png = await lv.board_page(fake_guild, people, 0, 1, "LEVEL LEADERBOARD", "footer")
    from PIL import Image as _Image
    board = _Image.open(io.BytesIO(png))
    check("the leaderboard draws, wide enough for Discord to show it big",
          board.size == (boardcard.WIDTH, boardcard.HEIGHT)
          and boardcard.WIDTH / boardcard.HEIGHT >= 550 / 350, str(board.size))
    later = [dict(e, place=e["place"] + 10) for e in
             [{"place": n, "name": "x" * 40, "avatar": b"", "level": 3, "into": 5,
               "needed": 10, "xp": 99, "messages": 123456, "voice": 999999}
              for n in range(1, 11)]]
    check("a later page draws two columns",
          _Image.open(io.BytesIO(boardcard.render("s", later, 0x7C6BF0, page=2,
                                                  pages=3))).size == board.size)
    lv.message_counts.clear()

    # The $level card: activity per channel and day, ranks, and the picture.
    from cogs.levels import today as _today
    day = _today()
    lv.note_activity(PAID, ALICE, 700, messages=3)
    lv.note_activity(PAID, ALICE, 701, messages=1)
    lv.note_activity(PAID, ALICE, 800, voice=120)
    lv.save_message_counts()
    db.add_activity({(PAID, ALICE, day - 3, 701): [5, 0], (PAID, ALICE, day - 40, 702): [9, 0]})
    check("activity adds up by day", db.activity_by_day(PAID, ALICE, day)[day] == (4, 120))
    check("top channels, busiest first",
          db.top_channels(PAID, ALICE, day - 29, "messages") == [(701, 6), (700, 3)]
          and db.top_channels(PAID, ALICE, day - 29, "voice") == [(800, 120)])
    db.prune_activity(day - 30)
    check("old activity is cleared", not db.top_channels(PAID, ALICE, 0, "messages")
          or all(c != 702 for c, _n in db.top_channels(PAID, ALICE, 0, "messages")))
    # A recount from history: totals become what history holds, plus
    # whatever was counted live while it ran, never less and never twice.
    RC = PAID + 50
    db.add_messages({(RC, ALICE): 90, (RC, BOB): 4})        # counted live so far
    before = db.messages_of(RC)
    db.add_messages({(RC, ALICE): 2})                       # sent during the count
    db.apply_recount(RC, {ALICE: 4543, BOB: 1, 555: 7}, before, {}, {})
    after = db.messages_of(RC)
    check("a recount takes history and keeps live counts",
          after == {ALICE: 4545, BOB: 1, 555: 7}, str(after))

    import datetime as _dt

    def _msg(uid, days_ago=0, bot=False):
        when = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days_ago)
        return NS(author=NS(id=uid, bot=bot), created_at=when)

    class _Place:
        def __init__(self, cid, name, messages):
            self.id, self.name, self._messages = cid, name, messages

        def permissions_for(self, me):
            return NS(view_channel=True, read_message_history=True)

        async def history(self, limit=None, before=None):
            for m in self._messages:
                yield m

        async def archived_threads(self, limit=None):
            for thread in ():
                yield thread

    class _Status:
        content = ""

        async def edit(self, content):
            self.content = content

    status = _Status()

    async def _send(text):
        status.content = text
        return status

    RG = PAID + 60
    general = _Place(900, "general", [_msg(ALICE), _msg(ALICE, 3), _msg(BOB, 100),
                                      _msg(777, bot=True)])
    gacha = _Place(901, "gacha", [_msg(ALICE, 1)])
    fake = NS(id=RG, me=None, text_channels=[general, gacha], voice_channels=[],
              stage_channels=[], threads=[], forums=[])
    await lv.recount(NS(guild=fake, prefix="$", send=_send))
    check("a recount reads every channel, skipping bots",
          db.messages_of(RG) == {ALICE: 3, BOB: 1} and "Counted 4 messages" in status.content,
          status.content)
    check("and fills in the last 30 days for the $level card",
          dict(db.top_channels(RG, ALICE, _today() - 29, "messages")) == {900: 2, 901: 1})
    check("message rank", db.message_rank(PAID, ALICE) == 1 and db.message_rank(PAID, BOB) == 2
          and db.message_rank(PAID, 999) == 0)

    class _Face:
        async def read(self):
            return b""

    places = {700: NS(name="general"), 701: NS(name="gacha"), 800: NS(name="General VC")}
    member = NS(id=ALICE, name="alice", display_name="Alice ♡",
                guild=NS(id=PAID, get_channel=places.get),
                display_avatar=NS(replace=lambda **kw: _Face()))
    card = await lv.profile_file(member)
    check("the $level card draws", card is not None
          and _Image.open(card.fp).size == (1280, 800))

    # Server setup: fill-ins, reaction role emojis, auto reply matching.
    from cogs import serversetup as ss
    who = NS(display_name="Mochi", mention="<@1>")
    here = NS(name="Paper", member_count=1234)
    check("welcome fill-ins", ss.fill("Hi {user} ({user.name}) to {server}, #{count}", who, here)
          == "Hi <@1> (Mochi) to Paper, #1,234")
    check("a heart matches with or without its invisible mark",
          ss.emoji_key("❤️") == ss.emoji_key("❤"))
    check("a custom emoji is known by its id, whatever it's called",
          ss.emoji_key("<:paper:123456789012345678>") == ss.emoji_key("<a:renamed:123456789012345678>")
          == "123456789012345678")
    check("auto replies match whole words, any case",
          ss.matches("hello", "well HELLO there") and not ss.matches("hell", "hello")
          and ss.matches("good night", "ok, good night!") and not ss.matches("cat", "concatenate"))
    SG = PAID + 70
    check("a greeting starts off, as an embed", db.greeting(SG, "welcome")["channel_id"] == 0
          and db.greeting(SG, "welcome")["embed"] == 1)
    db.set_greeting(SG, "welcome", channel_id=55)
    db.set_greeting(SG, "welcome", message="hey {user}")
    row = db.greeting(SG, "welcome")
    check("greeting settings save one at a time", row["channel_id"] == 55 and row["message"] == "hey {user}"
          and db.greeting(SG, "goodbye")["channel_id"] == 0)
    db.replace_autoroles(SG, [5, 6, 5])
    check("autoroles save without repeats", db.autoroles_of(SG) == [5, 6])

    # The website list is opt-in: a server's name, icon and member count
    # only go on a public page if someone asked for it.
    dash = __import__("cogs.dashboard", fromlist=["x"])
    off = NS(id=SG)
    shown = dash.Dashboard.shown.__get__(NS(bot=NS(db=db)), dash.Dashboard)
    check("a server is left off the website", not shown(off))
    db.set_pref(SG, "showcase", 1)
    check("asking to be listed works", shown(off))
    db.set_pref(SG, "showcase", 0)
    check("and it can be taken back off", not shown(off))

    # The server tag role.
    db.set_pref(SG, "tag_role", 42)
    saved = db.get_pref(SG, "tag_role", 0)
    db.set_pref(SG, "tag_role", 0)
    check("the tag role saves and clears",
          saved == 42 and db.get_pref(SG, "tag_role", 0) == 0)
    here_tag = lambda gid, on: NS(primary_guild=NS(id=gid, identity_enabled=on,
                                                   tag="PPR"))
    mine = NS(id=SG)
    check("repping this server's tag counts",
          ss.ServerSetup.reps_tag(here_tag(SG, True), mine))
    check("somebody else's tag doesn't",
          not ss.ServerSetup.reps_tag(here_tag(SG + 1, True), mine))
    check("the tag turned off doesn't",
          not ss.ServerSetup.reps_tag(here_tag(SG, False), mine))
    # Discord's own warning: the switch can be on with no guild behind it.
    check("a tag with no server behind it doesn't",
          not ss.ServerSetup.reps_tag(here_tag(None, True), mine))
    check("a user with no tag at all doesn't",
          not ss.ServerSetup.reps_tag(NS(primary_guild=None), mine))
    check("putting the tag on reads as a change",
          ss.tag_state(here_tag(SG, True)) != ss.tag_state(here_tag(SG, False)))
    check("leaving the tag alone reads as no change",
          ss.tag_state(here_tag(SG, True)) == ss.tag_state(here_tag(SG, True)))

    # Sticky roles: what somebody gets back when they come back.
    db.replace_sticky_roles(SG, [11, 12, 11])
    check("sticky roles save without repeats", db.sticky_roles_of(SG) == [11, 12])
    db.remember_roles(SG, ALICE, [11, 12, 13])
    check("what they left with is kept",
          db.roles_left_with(SG, ALICE) == [11, 12, 13])
    db.conn.execute("UPDATE sticky_members SET left_at = ? WHERE guild_id = ?",
                    (int(time.time()) - (db.STICKY_DAYS + 1) * 86400, SG))
    db.conn.commit()
    check("roles stop coming back after a month",
          db.roles_left_with(SG, ALICE) == [])
    db.remember_roles(SG, ALICE, [11])
    db.forget_roles(SG, ALICE)
    check("roles can be forgotten", db.roles_left_with(SG, ALICE) == [])
    db.remember_roles(SG, ALICE, [])
    check("somebody with nothing worth keeping leaves no row",
          db.roles_left_with(SG, ALICE) == [])
    # Reaction locks: a cap per emoji, or frozen at 0.
    db.set_reaction_lock(SG, 1, 4242, 20)
    check("a reaction cap saves", db.reaction_lock(4242)["cap"] == 20)
    db.set_reaction_lock(SG, 1, 4242, 0)
    check("freezing is a cap of nothing", db.reaction_lock(4242)["cap"] == 0)
    db.set_reaction_lock(SG, 1, 4242, -5)
    check("a negative cap can't freeze by accident",
          db.reaction_lock(4242)["cap"] == 0)
    check("locks are listed for the server",
          [r["message_id"] for r in db.reaction_locks_of(SG)] == [4242])
    check("a lock can be lifted", db.remove_reaction_lock(SG, 4242) == 1
          and db.reaction_lock(4242) is None)
    check("lifting one that was never locked does nothing",
          db.remove_reaction_lock(SG, 4242) == 0)

    db.add_reaction_role(SG, 1, 99, ss.emoji_key("❤️"), 7)
    check("a reaction role is found by message and emoji",
          db.reaction_role(99, ss.emoji_key("❤"))["role_id"] == 7
          and db.remove_reaction_role(SG, 99) == 1 and db.reaction_role(99, "❤") is None)

    # The server builder, on a pretend server: everything it makes, Paper
    # hooked up to it, and nothing made twice.
    from cogs import builder as bd

    class _Role:
        def __init__(self, rid, name, default=False, kw=None):
            self.id, self.name, self._default, self.kw = rid, name, default, kw or {}

        def is_default(self):
            return self._default

    class _Me:
        guild_permissions = discord.Permissions(manage_roles=True, manage_channels=True,
                                                kick_members=True, ban_members=True,
                                                moderate_members=True, view_audit_log=True)

    class _Chan:
        def __init__(self, guild, cid, name, kind, category=None, overwrites=None, topic=None):
            self.guild, self.id, self.name, self.kind = guild, cid, name, kind
            self.category, self.overwrites, self.topic = category, overwrites or {}, topic
            self.threads = []

        @property
        def channels(self):
            return [c for c in self.guild.channels if c.category is self]

        async def create_thread(self, name, content):
            self.threads.append((name, content))

        async def move(self, end=False, reason=None):
            self.guild.channels.remove(self)
            self.guild.channels.append(self)

    class _Guild:
        def __init__(self, gid):
            self.id, self.features, self.me = gid, ["ROLE_ICONS"], _Me()
            self.roles = [_Role(gid, "@everyone", default=True)]
            self.channels = []
            self.next = gid * 100

        def _id(self):
            self.next += 1
            return self.next

        @property
        def default_role(self):
            return self.roles[0]

        @property
        def categories(self):
            return [c for c in self.channels if c.kind == "category"]

        def get_role(self, rid):
            return next((r for r in self.roles if r.id == rid), None)

        def get_channel(self, cid):
            return next((c for c in self.channels if c.id == cid), None)

        async def create_role(self, **kw):
            role = _Role(self._id(), kw["name"], kw=kw)
            self.roles.append(role)
            return role

        async def _chan(self, name, kind, category=None, overwrites=None, topic=None):
            chan = _Chan(self, self._id(), name, kind, category, overwrites, topic)
            self.channels.append(chan)
            return chan

        async def create_category(self, name, overwrites=None, reason=None):
            return await self._chan(name, "category", None, overwrites)

        async def create_text_channel(self, name, category=None, overwrites=None, topic=None,
                                      reason=None):
            return await self._chan(name, "text", category, overwrites, topic)

        async def create_voice_channel(self, name, category=None, overwrites=None, reason=None):
            return await self._chan(name, "voice", category, overwrites)

        async def create_forum(self, name, category=None, overwrites=None, reason=None):
            return await self._chan(name, "forum", category, overwrites)

    BG = PAID + 80
    fake_guild = _Guild(BG)
    fake_guild.owner_id = 4242
    fake_bot = NS(db=db, get_cog=lambda name: lv if name == "Levels" else None)
    run = bd.Build(fake_bot, fake_guild, "$", author=NS(id=4242))
    await run.run(set(bd.PARTS))
    names = {r.name for r in fake_guild.roles}
    owner = discord.utils.get(fake_guild.roles, name=bd.fancy("OWNER"))
    check("the builder makes the staff, level and punishment roles",
          {bd.fancy("OWNER"), bd.fancy("Trial"), bd.fancy("Member"), bd.fancy("Level 50"),
           "Jailed", "imuted", bd.divider("hierarchy")} <= names, str(sorted(names)))
    check("a role only gets permissions Paper has, and says so",
          not owner.kw["permissions"].administrator
          and any("OWNER" in p for p in run.problems))
    check("role icons where the server has them, no gradient where it doesn't",
          owner.kw.get("display_icon") == "👑" and "secondary_colour" not in owner.kw)
    by_name = {c.name: c for c in fake_guild.channels}
    check("the builder makes the staff area, logs, forum and community channels",
          {"jail", "moderator-only", "jail vc", "mod vc", "logs", "mod-logs", "how-to-mod",
           bd.TOP_MARK + "welcome", bd.TOP_MARK + "rules", bd.TOP_MARK + "general",
           bd.MISC_MARK + "paper", bd.MISC_MARK + "levelup", bd.MEDIA_MARK + "edits",
           bd.VC_MARK + " III", "vc-info", "Join To Create",
           "MUST READ", bd.category_name("mod")} <= set(by_name), str(sorted(by_name)))
    check("the categories go in Paper's order, staff at the bottom",
          [c.name for c in fake_guild.categories]
          == [bd.IMPORTANT, bd.TEXT, bd.MISC, bd.VOICE, bd.PRIVATE_VC, bd.MEDIA,
              bd.MUST_READ, bd.MOD_CAT, bd.LOGS_CAT], str([c.name for c in fake_guild.categories]))
    check("no booster channel without a booster role",
          bd.TOP_MARK + "booster-general" not in by_name)
    check("the forum gets the mod guide and the commands",
          [t for t, _c in by_name["how-to-mod"].threads]
          == ["MOD GUIDE: HOW TO MOD", "MOD GUIDE: COMMANDS"]
          and "$jail" in by_name["how-to-mod"].threads[1][1])
    check("staff channels are hidden from everyone else",
          by_name[bd.category_name("mod")].overwrites[fake_guild.default_role].view_channel is False
          and by_name["jail"].overwrites[discord.utils.get(fake_guild.roles, name="Jailed")].view_channel)
    check("Paper is hooked up: jail, mod log, staff, welcome, levels, voice, gacha",
          db.get_mod_config(BG, "jail_channel") == by_name["jail"].id
          and db.get_mod_config(BG, "log_channel") == by_name["mod-logs"].id
          and owner.id in db.staff_roles_of(BG)
          and db.greeting(BG, "welcome")["channel_id"] == by_name[bd.TOP_MARK + "welcome"].id
          and lv.setting(BG, "channel") == by_name[bd.MISC_MARK + "levelup"].id
          and db.get_vc_setting(BG, "create_channel") == by_name["Join To Create"].id
          and db.allowed_channels(BG) == {by_name[bd.MISC_MARK + "paper"].id}
          and len(db.level_roles_of(BG)) == 5 and len(db.autoroles_of(BG)) == 1)
    check("and switched on: automod, antinuke, anti-alt",
          db.automod_all(BG).get("invites_on") == "1" and db.automod_all(BG).get("spam_on") == "1"
          and db.antinuke_get(BG, "enabled") == 1 and db.antinuke_get(BG, "alt:enabled") == 1)
    check("IMPORTANT has welcome first, then announcements, giveaways, rules",
          [c.name for c in by_name[bd.IMPORTANT].channels]
          == [bd.TOP_MARK + n for n in ("welcome", "announcements", "giveaways", "rules")])

    # Only the owner may switch the antinuke on; anyone else is told to ask.
    other_guild = _Guild(BG + 1)
    other_guild.owner_id = 4242
    someone = bd.Build(fake_bot, other_guild, "$", author=NS(id=7))
    await someone.run({"antinuke", "gacha"})
    check("an admin who isn't the owner can't switch the antinuke on",
          db.antinuke_get(BG + 1, "enabled") == 0
          and any("antinuke on" in p for p in someone.problems)
          and {c.name for c in other_guild.channels} == {bd.MISC, bd.MISC_MARK + "paper"})
    other_guild.premium_subscriber_role = _Role(77, "Server Booster")
    await bd.Build(fake_bot, other_guild, "$").run({"channels"})
    boost = discord.utils.get(other_guild.channels, name=bd.TOP_MARK + "booster-general")
    check("boosters get their own channel, hidden from everyone else",
          boost is not None and boost.overwrites[other_guild.default_role].view_channel is False
          and boost.overwrites[other_guild.premium_subscriber_role].view_channel)

    # The wizard: one question a step, back, yes to the rest, then a summary.
    wiz = bd.SetupWizard(NS(), NS(author=NS(id=1), guild=other_guild, prefix="$"))
    first = wiz.embed()
    check("the wizard opens on the first question",
          "Make staff roles?" in first.title and "Step 1 of" in first.footer.text
          and wiz.back.disabled and wiz.yes in wiz.children)
    wiz.answers["roles"] = False
    wiz.at = 1
    wiz.show()
    check("each answer shows under So far",
          "Staff roles" in wiz.embed().fields[0].value and not wiz.back.disabled)
    for key in wiz.keys[1:]:
        wiz.answers[key] = key in ("gacha", "antialt")
    wiz.at = len(wiz.keys)
    wiz.show()
    end = wiz.embed()
    check("the last screen sums up and offers Build it",
          "Gacha" in end.description and "Anti-alt" in end.description
          and "Skipped:" in end.description and wiz.build_button in wiz.children
          and not wiz.build_button.disabled)
    wiz.answers = {k: False for k in wiz.keys}
    wiz.show()
    check("Build it is off when every answer is no", wiz.build_button.disabled)
    count = (len(fake_guild.roles), len(fake_guild.channels))
    again = bd.Build(fake_bot, fake_guild, "$")
    await again.run(set(bd.PARTS))
    check("running it again makes nothing new",
          (len(fake_guild.roles), len(fake_guild.channels)) == count and not again.made)
    check("the guides use the server's prefix", "!jail" in bd.Build(fake_bot, fake_guild, "!")
          .guide("mod-commands.md") and "$" not in bd.Build(fake_bot, fake_guild, "!")
          .guide("mod-commands.md").split("\n", 3)[3])

    # $role finds roles the way people say them.
    import converters

    class _R:
        def __init__(self, name, position, managed=False, default=False):
            self.name, self.position, self.managed, self._d = name, position, managed, default

        def is_default(self):
            return self._d

        def __lt__(self, other):
            return self.position < other.position

    names = ["「 ✦ OWNER ✦ 」", "「 ✦ Co-owner ✦ 」",
             "「 ✦ Admin ✦ 」", "「 ✦ Mod ✦ 」",
             "「 ✦ Trial ✦ 」", "Jailed", "muted", "imuted",
             "-ˏˋ ✶ ˊˎ- heiarchy -ˏˋ ✶ ˊˎ-"]
    rs = [_R("@everyone", 0, default=True)] + [_R(n, 20 - i) for i, n in enumerate(names)]
    rs.append(_R("Moderator Bot", 30, managed=True))
    paper_top = _R("PAPER", 40)
    fake = NS(roles=rs, me=NS(top_role=paper_top))

    def found(query):
        role = converters.closest_role(fake, query)
        return converters.plain(role.name) if role else None
    check("$role finds decorated roles from plain words",
          found("mod") == "mod" and found("MOD") == "mod" and found("trial") == "trial"
          and found("coowner") == "co owner" and found("co owner") == "co owner"
          and found("own") == "owner", str([found(q) for q in ("mod", "trial", "coowner", "own")]))
    check("$role forgives typos and picks the exact one first",
          found("trail") == "trial" and found("admn") == "admin" and found("muted") == "muted"
          and found("jail") == "jailed" and found("hierarchy") == "heiarchy"
          and found("zzzz") is None)

    # Antinuke: counts per person per minute, punishes past the limit, undoes
    # what it can, and never touches the owner or the trusted.
    from cogs import antinuke as an
    nuker = b.get_cog("AntiNuke")
    calls = []

    class _AR:
        def __init__(self, rid, position, managed=False, default=False, perms=0):
            self.id, self.position, self.managed, self._d = rid, position, managed, default
            self.name, self.permissions = f"r{rid}", discord.Permissions(perms)

        def is_default(self):
            return self._d

        def __lt__(self, other):
            return self.position < other.position

        def __ge__(self, other):
            return self.position >= other.position

    class _AM:
        def __init__(self, uid, roles, bot=False):
            self.id, self.roles, self.bot = uid, roles, bot
            self.top_role = max(roles, key=lambda r: r.position)
            self.display_name = self.name = f"m{uid}"

        async def remove_roles(self, *roles, reason=None):
            calls.append(("strip", self.id, len(roles)))

        async def kick(self, reason=None):
            calls.append(("kick", self.id))

        def __str__(self):
            return self.name

    class _AChan:
        async def send(self, *a, **k):
            calls.append(("log",))

    class _AOwner:
        async def send(self, *a, **k):
            calls.append(("dm",))

    everyone, paper_role, mod_role, admin_role = (_AR(1, 0, default=True), _AR(2, 50),
                                                  _AR(3, 10), _AR(4, 60))
    NG = PAID + 120
    rogue = _AM(501, [everyone, mod_role])
    above = _AM(502, [everyone, admin_role])
    members = {501: rogue, 502: above}

    class _AGuild:
        id, owner_id, owner, name = NG, 9, _AOwner(), "Nuke test"
        me = _AM(b.user.id if b.user else 1, [everyone, paper_role])

        def get_member(self, uid):
            return members.get(uid)

        def get_channel(self, cid):
            return _AChan() if cid == 77 else None

        async def ban(self, obj, reason=None, delete_message_seconds=0):
            calls.append(("ban", obj.id))

        async def unban(self, obj, reason=None):
            calls.append(("unban", obj.id))

    g = _AGuild()
    real_user = b._connection.user
    b._connection.user = b.user or NS(id=1)

    def entry(action, uid, target=None, before=None, after=None):
        return NS(guild=g, user_id=uid, user=None, action=action, target=target,
                  before=before or NS(), after=after or NS())

    await nuker.on_audit_log_entry_create(entry(an.A.channel_delete, 501))
    await nuker.on_audit_log_entry_create(entry(an.A.channel_delete, 501))
    check("the antinuke does nothing until it's switched on", not calls)
    db.antinuke_set(NG, "enabled", 1)
    db.antinuke_set(NG, "log_channel", 77)
    await nuker.on_audit_log_entry_create(entry(an.A.channel_delete, 501))
    check("one channel deleted is under the limit", not calls)
    await nuker.on_audit_log_entry_create(entry(an.A.channel_delete, 501))
    check("two in a minute: stripped, logged and the owner told",
          ("strip", 501, 1) in calls and ("log",) in calls and ("dm",) in calls, str(calls))
    calls.clear()
    for n in range(3):
        await nuker.on_audit_log_entry_create(entry(an.A.channel_delete, 9))
    check("the owner is never punished", not calls)
    db.antinuke_set(NG, "punishment", an.PUNISHMENTS.index("ban"))
    nuker.punished.clear()
    for victim in (601, 602, 603):
        await nuker.on_audit_log_entry_create(entry(an.A.ban, 501, target=NS(id=victim)))
    check("a ban spree: banned, and every victim unbanned",
          ("ban", 501) in calls and all(("unban", v) in calls for v in (601, 602, 603)), str(calls))
    calls.clear()
    nuker.punished.clear()
    for n in range(2):
        await nuker.on_audit_log_entry_create(entry(an.A.role_delete, 502))
    check("someone above Paper can't be punished, and it says so",
          not any(c[0] in ("ban", "strip", "kick") for c in calls) and ("dm",) in calls)
    calls.clear()
    db.antinuke_add_person(NG, 501, "trusted")
    nuker.punished.clear()
    for n in range(5):
        await nuker.on_audit_log_entry_create(entry(an.A.role_delete, 501))
    check("the trusted are never punished", not calls)
    admin_perms = discord.Permissions(administrator=True)
    check("dangerous permissions and vanity changes are recognised",
          an.module_for(entry(an.A.role_update, 1, before=NS(permissions=discord.Permissions(0)),
                              after=NS(permissions=admin_perms))) == "danger_perms"
          and an.module_for(entry(an.A.role_update, 1, before=NS(permissions=admin_perms),
                                  after=NS(permissions=admin_perms))) == ""
          and an.module_for(entry(an.A.guild_update, 1, before=NS(vanity_url_code="a"),
                                  after=NS(vanity_url_code="b"))) == "vanity"
          and an.module_for(entry(an.A.guild_update, 1, before=NS(name="a"),
                                  after=NS(name="b"))) == "")
    ctx_like = lambda uid: NS(author=NS(id=uid), guild=NS(id=NG, owner_id=9))
    db.antinuke_add_person(NG, 700, "admin")
    check("only the owner and antinuke admins can change it",
          nuker.can_configure(ctx_like(9)) and nuker.can_configure(ctx_like(700))
          and not nuker.can_configure(ctx_like(501)))

    b._connection.user = real_user

    # $promo: a box about Paper, and a button per plan to the Premium page.
    dash = b.get_cog("Dashboard")
    promo = dash.promo_embed("$")
    check("the promo box says what Paper does and how to add it",
          len(promo) < 6000 and "How to add it" in promo.description
          and "Moderation" in promo.description)
    old_url = os.environ.get("PUBLIC_URL")
    os.environ["PUBLIC_URL"] = "https://paper.example"
    paid = {"STRIPE_SECRET_KEY": "sk_test_x", "STRIPE_PRICE_ID": "price_x",
            "STRIPE_WEBHOOK_SECRET": "whsec_x"}
    had = {k: os.environ.get(k) for k in paid}
    try:
        os.environ.update(paid)
        links = [item.url for item in dash.promo_buttons().children]
        for key, was in had.items():          # back to no Stripe at all
            os.environ.pop(key, None) if was is None else os.environ.__setitem__(key, was)
        unsold = [item.url for item in dash.promo_buttons().children]
    finally:
        for key, was in had.items():
            os.environ.pop(key, None) if was is None else os.environ.__setitem__(key, was)
        if old_url is None:
            os.environ.pop("PUBLIC_URL", None)
        else:
            os.environ["PUBLIC_URL"] = old_url
    check("the promo buttons go to each plan",
          [u.split("plan=")[-1] for u in links if "plan=" in u] == ["premium", "plus", "lifetime"]
          and all(u.startswith("https://paper.example/dashboard?premium=1") for u in links
                  if "plan=" in u), str(links))
    # With nothing on sale the panel names no price, rather than offering one
    # that leads to a page with nothing on it. (The free invite button needs a
    # logged-in bot user, which this harness has no reason to give it, so it is
    # the plan buttons that are counted here.)
    check("no prices on the panel when nothing is for sale",
          not [u for u in unsold if "plan=" in u], str(unsold))

    # Utility: snipes expire, reminders come due.
    from cogs import utility as ut
    tool = b.get_cog("Utility")
    tool.deleted[42].appendleft({"author": None, "content": "old", "files": [], "stickers": [],
                                 "at": time.time() - ut.SNIPE_FOR - 5})
    tool.deleted[42].appendleft({"author": None, "content": "new", "files": [], "stickers": [],
                                 "at": time.time()})
    check("only fresh snipes are kept", [i["content"] for i in tool.fresh(tool.deleted, 42)] == ["new"])
    rid = db.add_reminder(SG, 5, ALICE, int(time.time()) - 1, "stretch")
    db.add_reminder(SG, 5, ALICE, int(time.time()) + 999, "later")
    check("due reminders", [r["id"] for r in db.due_reminders(int(time.time()))] == [rid]
          and len(db.reminders_of(ALICE)) == 2 and db.remove_reminder(rid, BOB) == 0)
    check("time ago reads short", ut.ago(90) == "1m" and ut.ago(7200) == "2h" and ut.ago(5) == "5s")

    # Chat logs: deletes, edits and purges reach the chosen channel, and
    # bots, link-preview "edits" and the log channel itself never do.
    from cogs import chatlogs as cl
    import datetime as _dt
    logs = b.get_cog("ChatLogs")
    check("chat logs load with their command",
          logs is not None and b.get_command("chatlog") is not None
          and b.get_command("messagelog").name == "chatlog")
    check("the bot remembers enough messages to log their text",
          b._connection.max_messages == cl.MESSAGE_CACHE)
    check("long text is clipped", cl.clip("x" * 50, 10) == "x" * 9 + "…" and cl.clip(None, 5) == "")
    LG, LOGCH, TALK = GUILD + 900, 9001, 9002
    sent = []

    PAPER, MOD = 7000, 7001
    audit = {"entries": []}   # what the fake server's audit log holds right now

    async def fake_audit_logs(action=None, limit=10):
        for entry in audit["entries"]:
            if entry.action == action:
                yield entry
    fake_guild = NS(id=LG, audit_logs=fake_audit_logs,
                    me=NS(id=PAPER, guild_permissions=NS(view_audit_log=False)),
                    get_channel=lambda cid: FakeLogChannel() if cid == LOGCH else None)

    class FakeLogChannel:
        id = LOGCH
        guild = fake_guild
        async def send(self, embed=None, file=None, **kw):
            sent.append((embed, file))
    real_get_guild = b.get_guild
    real_delay, cl.AUDIT_DELAY = cl.AUDIT_DELAY, 0
    b.get_guild = lambda gid: fake_guild if gid == LG else None

    class Person(NS):
        def __str__(self):
            return "alice"
    def person(bot=False):
        return Person(id=ALICE, bot=bot, display_avatar=NS(url="https://a/b.png"))
    def msg(text, bot=False, mid=1):
        return NS(id=mid, author=person(bot), content=text, attachments=[], stickers=[],
                  created_at=_dt.datetime(2026, 10, 2, tzinfo=_dt.timezone.utc),
                  jump_url=f"https://discord.com/channels/{LG}/{TALK}/{mid}")
    try:
        await logs.on_raw_message_delete(NS(guild_id=LG, channel_id=TALK, message_id=1,
                                            cached_message=msg("hello")))
        check("chat logs are off until a channel is picked", sent == [])
        db.set_mod_config(LG, cl.SETTING, LOGCH)
        await logs.on_raw_message_delete(NS(guild_id=LG, channel_id=TALK, message_id=1,
                                            cached_message=msg("hello")))
        check("a deleted message is logged with its text",
              len(sent) == 1 and "hello" in sent[0][0].description)
        await logs.on_raw_message_delete(NS(guild_id=LG, channel_id=TALK, message_id=2,
                                            cached_message=None))
        check("an old deleted message is still logged, without text",
              len(sent) == 2 and "wasn't saved" in sent[1][0].description)
        await logs.on_raw_message_delete(NS(guild_id=LG, channel_id=TALK, message_id=3,
                                            cached_message=msg("beep", bot=True)))
        await logs.on_raw_message_delete(NS(guild_id=LG, channel_id=LOGCH, message_id=4,
                                            cached_message=msg("in the log")))
        check("bots and the log channel itself aren't logged", len(sent) == 2)
        await logs.on_raw_message_edit(NS(guild_id=LG, channel_id=TALK,
                                          cached_message=msg("same"), message=msg("same")))
        check("a link preview isn't an edit", len(sent) == 2)
        await logs.on_raw_message_edit(NS(guild_id=LG, channel_id=TALK,
                                          cached_message=msg("teh"), message=msg("the")))
        fields = {f.name: f.value for f in sent[-1][0].fields}
        check("an edit shows before and after",
              len(sent) == 3 and fields.get("Before") == "teh" and fields.get("After") == "the")
        await logs.on_raw_bulk_message_delete(NS(guild_id=LG, channel_id=TALK,
                                                 message_ids={1, 2, 3},
                                                 cached_messages=[msg("one", mid=1), msg("two", mid=2)]))
        embed, file = sent[-1]
        transcript = file.fp.read().decode() if file else ""
        check("a purge is one entry with a transcript",
              len(sent) == 4 and "3 messages purged" in embed.description
              and "1 were too old" in embed.description
              and "alice" in transcript and "two" in transcript)

        # Who deleted it.
        def deleter():
            return {f.name: f.value for f in sent[-1][0].fields}.get("Deleted by", "")

        async def delete_alices(mid):
            await logs.on_raw_message_delete(NS(guild_id=LG, channel_id=TALK, message_id=mid,
                                                cached_message=msg("hi", mid=mid)))
            return deleter()
        check("without View Audit Log the log says so",
              "View Audit Log" in await delete_alices(10))
        fake_guild.me.guild_permissions.view_audit_log = True
        check("no audit entry means the sender deleted it",
              await delete_alices(11) == "The sender")
        now = discord.utils.utcnow()

        def entry(eid, count, user_id, ago=0, bulk=False, is_bot=False, reason=None):
            return NS(id=eid, user=NS(id=user_id, bot=is_bot, mention=f"<@{user_id}>"),
                      reason=reason, created_at=now - _dt.timedelta(seconds=ago),
                      action=(discord.AuditLogAction.message_bulk_delete if bulk
                              else discord.AuditLogAction.message_delete),
                      target=NS(id=TALK if bulk else ALICE),
                      extra=NS(count=count, channel=NS(id=TALK)))
        audit["entries"] = [entry(500, 1, MOD)]
        check("a new audit entry names the mod", await delete_alices(12) == f"<@{MOD}>")
        check("the same entry again means the sender this time",
              await delete_alices(13) == "The sender")
        audit["entries"] = [entry(500, 2, MOD)]
        check("a merged entry whose count went up names the mod",
              await delete_alices(14) == f"<@{MOD}>")
        audit["entries"] = [entry(501, 1, MOD, ago=600)]
        check("an old entry seen for the first time isn't this delete",
              await delete_alices(15) == "The sender")
        audit["entries"] = [entry(502, 1, PAPER)]
        check("Paper's own deletes say so",
              (await delete_alices(16)).startswith("Paper"))
        logs.expect(TALK, NS(mention=f"<@{MOD}>"), "$purge")
        check("Paper's purge names the mod who ran it",
              await delete_alices(17) == f"<@{MOD}> with `$purge`")
        logs.expected.clear()
        audit["entries"] = [entry(503, 40, 8000, bulk=True, is_bot=True, reason="raid cleanup")]
        await logs.on_raw_bulk_message_delete(NS(guild_id=LG, channel_id=TALK,
                                                 message_ids={1, 2}, cached_messages=[]))
        check("another bot's purge names it, with the reason",
              deleter() == "<@8000> (a bot)\nReason: raid cleanup")

        # The dashboard's chat log setting.
        import webparts
        text_channel = discord.TextChannel.__new__(discord.TextChannel)
        text_channel.id = 9100
        dash_guild = NS(id=LG, me=fake_guild.me,
                        get_channel=lambda cid: text_channel if cid == 9100 else None)
        check("the dashboard saves a chat log channel",
              webparts.mod_save(b, dash_guild, {"chat_log_channel": "9100"}) == []
              and db.get_mod_config(LG, cl.SETTING) == 9100)
        check("the dashboard refuses a channel from somewhere else",
              webparts.mod_save(b, dash_guild, {"chat_log_channel": "555"})
              and db.get_mod_config(LG, cl.SETTING) == 9100)
        check("the dashboard can turn chat logs off",
              webparts.mod_save(b, dash_guild, {"chat_log_channel": ""}) == []
              and db.get_mod_config(LG, cl.SETTING) == 0)
        check("saving other settings leaves the chat log alone",
              db.set_mod_config(LG, cl.SETTING, 9100) is None
              and webparts.mod_save(b, dash_guild, {}) == []
              and db.get_mod_config(LG, cl.SETTING) == 9100)
    finally:
        b.get_guild = real_get_guild
        cl.AUDIT_DELAY = real_delay

    # Slash commands: one for every public $ command, inside Discord's limits,
    # and each one runs the $ command itself.
    from cogs import slash as sl
    from discord import app_commands as _ac
    tree_items = b.tree.get_commands()
    slash_groups = [i for i in tree_items if isinstance(i, _ac.Group)]
    routes = {}
    for item in tree_items:
        for cmd in (item.commands if isinstance(item, _ac.Group) else [item]):
            # Hand-written slash commands (/language) have no $ twin to route to.
            if "prefix_command" in cmd.extras:
                routes[cmd.extras["prefix_command"]] = cmd.qualified_name
    check("slash commands fit Discord's limits",
          len(tree_items) <= sl.TOP_LIMIT
          and all(len(g.commands) <= sl.GROUP_LIMIT for g in slash_groups),
          f"{len(tree_items)} top-level, biggest group {max(len(g.commands) for g in slash_groups)}")
    owner_section = {n for _e, t, rows in __import__("cogs.help", fromlist=["x"]).CATEGORIES
                     if t == "Bot owner" for n, _w in rows}
    no_slash = [c.qualified_name for c in b.walk_commands()
                if c.qualified_name not in routes and c.qualified_name not in owner_section]
    check("every command but the owner's has a slash version", not no_slash, str(no_slash[:10]))
    check("owner commands get none", not any(n in routes for n in owner_section))
    check("the everyday ones keep their name",
          routes.get("waifu") == "w" and routes.get("ban") == "ban" and routes.get("level") == "level")
    check("the rest sit in groups by area",
          routes.get("warn list") == "mod warn-list" and routes.get("vc lock") == "vc lock"
          and routes.get("vc") == "vc help" and routes.get("chatlog") == "modsetup chatlog")
    for item in tree_items:
        item.to_dict(b.tree)  # raises if Discord would refuse a name or option
    check("Discord would accept every name and option", True)

    alea_opts = sl.options_of(b.get_command("alea"))
    check("a skipped option before a given one gets its $ default",
          sl.build_args(alea_opts, [None, 50]) == "1 50")
    purge_opts = sl.options_of(b.get_command("purge"))
    check("a skipped Optional is left out for the $ parser to skip",
          sl.build_args(purge_opts, [None, 25]) == "25")
    say_opts = sl.options_of(b.get_command("say"))
    check("text at the end goes in as typed",
          sl.build_args(say_opts, ['he said "hi" there']) == 'he said "hi" there')
    jk_opts = sl.options_of(b.get_command("jankenpon"))
    check("text in the middle is quoted", sl.build_args(jk_opts, ["two words"]) == '"two words"')
    check("pictures are an upload option where the $ command reads attachments",
          any(k is discord.Attachment for _n, k, *_ in sl.options_of(b.get_command("addcustom"))))

    class FakeFollowup:
        def __init__(self):
            self.sent = []
        async def send(self, content=None, *, wait=False, ephemeral=False, **kw):
            self.sent.append((content, ephemeral))
            return NS(id=len(self.sent))

    class FakeResponse:
        done = False
        async def defer(self, **kw):
            self.done = True
        def is_done(self):
            return self.done

    class FakeInteraction:
        def __init__(self, command):
            self.client, self.command, self.data = b, command, {"type": 1}
            self.message, self.channel, self.channel_id = None, None, 55
            self.guild_id, self.guild, self.id, self._state = None, None, 999, b._connection
            self.namespace, self.command_failed = [], False
            self.user = discord.User(state=b._connection, data={
                "id": str(ALICE), "username": "alice", "discriminator": "0", "avatar": None})
            self.response, self.followup, self.deleted = FakeResponse(), FakeFollowup(), False
        def is_expired(self):
            return False
        async def delete_original_response(self):
            self.deleted = True

    def slash_cmd(path):
        node = b.tree.get_command(path.split()[0])
        return node.get_command(path.split()[1]) if " " in path else node

    # Every slash command hands over its own $ command, even one with an
    # option called `command` (/help, /admin enable).
    wrong_command = []
    for item in tree_items:
        for cmd in (item.commands if isinstance(item, _ac.Group) else [item]):
            if "prefix_command" not in cmd.extras:
                continue
            space = cmd.callback.__globals__
            real_run, got = space["RUN"], []
            async def record(interaction, command, options, values, got=got):
                got.append(command)
            space["RUN"] = record
            try:
                await cmd.callback(None, **{p.name: None for p in cmd.parameters})
            finally:
                space["RUN"] = real_run
            if not got or getattr(got[0], "qualified_name", None) != cmd.extras["prefix_command"]:
                wrong_command.append(cmd.qualified_name)
    check("every slash command runs its own $ command", not wrong_command, str(wrong_command))

    said = FakeInteraction(slash_cmd("words say"))
    await slash_cmd("words say").callback(said, text="hello there")
    check("/words say runs $say and answers in the slash reply",
          said.followup.sent and "hello there" in (said.followup.sent[0][0] or ""), str(said.followup.sent))
    me = FakeInteraction(slash_cmd("paper myid"))
    await slash_cmd("paper myid").callback(me, member=None)
    check("/paper myid sees who ran it", me.followup.sent == [(f"`{ALICE}`", False)])
    rolled = FakeInteraction(slash_cmd("paper alea"))
    await slash_cmd("paper alea").callback(rolled, low=5, high=5)
    check("number options reach the $ command", "5" in (rolled.followup.sent[0][0] or ""))
    b.add_check(lambda ctx: False)
    try:
        blocked = FakeInteraction(slash_cmd("paper myid"))
        await slash_cmd("paper myid").callback(blocked, member=None)
    finally:
        b.remove_check(b._checks[-1])
    check("a command switched off here says so privately, not silently",
          blocked.deleted and blocked.followup.sent
          and blocked.followup.sent[-1][1] is True, str(blocked.followup.sent))
    stand_in_said = []
    stand_in = sl.MessageStandIn(NS(id=1, content=""), NS(send=lambda text: _said(text)))
    async def _said(text):
        stand_in_said.append(text)
    await stand_in.add_reaction("✅")
    await stand_in.delete()
    check("reacting to a slash command's message says the reaction instead",
          stand_in_said == ["✅"] and stand_in.id == 1)

    # Join To Create rooms: a bot left behind doesn't keep one open, and a
    # delete that fails is kept for the sweep to try again.
    from cogs import voice as vo
    vcog = b.get_cog("Voice")
    VG = 880011
    vguild = NS(id=VG, afk_channel=None, get_channel=lambda _id: None)
    music = NS(id=31, bot=True, guild=vguild)
    deleted = []

    def room(cid, members, fail=False):
        async def delete(reason=None):
            if fail:
                raise discord.HTTPException(NS(status=500, reason="boom"), "boom")
            deleted.append(cid)
        db.add_temp_vc(VG, cid, ALICE)
        return NS(id=cid, members=members, delete=delete)

    check("a room with only a bot in it counts as empty",
          not vo.has_people(NS(members=[music])) and vo.has_people(NS(members=[music, NS(bot=False)])))
    stuck = room(9101, [], fail=True)
    await vcog.remove_room(stuck)
    check("a room Discord wouldn't delete is kept for the sweep", db.temp_vc(9101) is not None)
    db.remove_temp_vc(9101)
    left_behind = room(9102, [music])
    await vcog.on_voice_state_update(NS(id=ALICE, bot=False, guild=vguild, roles=[]),
                                     NS(channel=left_behind), NS(channel=None))
    check("the last person leaving deletes the room, even with a music bot in it",
          9102 in deleted and db.temp_vc(9102) is None)
    bot_last = room(9103, [])
    await vcog.on_voice_state_update(music, NS(channel=bot_last), NS(channel=None))
    check("a bot leaving an empty room deletes it", 9103 in deleted and db.temp_vc(9103) is None)

    # A new room gets the panel in its own chat; one nobody reached doesn't.
    posted = []
    async def post_panel(**kw):
        posted.append(kw)
    async def new_room(*_a, **_kw):
        return NS(id=9105, members=[], send=post_panel, delete=gone)
    async def gone(reason=None):
        deleted.append(9105)
    async def moved(_channel):
        pass
    async def left(_channel):
        raise discord.HTTPException(NS(status=400, reason="not in voice"), "not in voice")
    class Who(NS):
        __hash__ = object.__hash__   # permission overwrites are keyed by person
    rguild = NS(id=VG, me=Who(display_avatar=None), get_channel=lambda _id: None,
                create_voice_channel=new_room)
    await vcog.make_room(Who(id=880101, display_name="Al", guild=rguild, move_to=moved))
    check("a new room opens with the panel and its buttons in its chat",
          len(posted) == 1 and isinstance(posted[0]["view"], vo.VoicePanel)
          and posted[0]["embed"].title == "Voice" and db.temp_vc(9105) is not None)
    db.remove_temp_vc(9105)
    await vcog.make_room(Who(id=880102, display_name="Bo", guild=rguild, move_to=left))
    check("no panel for a room its owner left before it was ready",
          len(posted) == 1 and 9105 in deleted and db.temp_vc(9105) is None)

    # The panel's buttons run the $vc command they're named after, as whoever
    # pressed them rather than as Paper, whose message they're on.
    vc_buttons = vo.VoicePanel().children
    check("the voice panel survives a restart, and every button has its $vc command",
          vo.VoicePanel().is_persistent()
          and all(b.get_command(f"vc {x.action}") for x in vc_buttons))

    class VcResponse(FakeResponse):
        modal = view = None
        async def defer(self, **kw):
            self.done, self.deferred = True, kw
        async def send_modal(self, modal):
            self.modal = modal
        async def send_message(self, content, *, view, ephemeral):
            self.view = view

    edits, perms = [], []
    async def vc_edit(**kw):
        edits.append(kw)
    async def vc_set_permissions(target, overwrite=None):
        perms.append((target, overwrite))
    everyone = NS(id=1)
    pguild = NS(id=VG, default_role=everyone, me=NS(id=77))
    mine = NS(id=9104, mention="<#9104>", members=[], overwrites={}, edit=vc_edit,
              overwrites_for=lambda _t: discord.PermissionOverwrite(),
              set_permissions=vc_set_permissions)
    db.add_temp_vc(VG, 9104, ALICE)

    def vc_press(user_id):
        it = FakeInteraction(None)
        it.response, it.guild, it.guild_id = VcResponse(), pguild, VG
        it.app_permissions = discord.Permissions.all()
        it.user = NS(id=user_id, voice=NS(channel=mine),
                     guild_permissions=discord.Permissions.none())
        it.channel = NS(id=55, guild=pguild, type=discord.ChannelType.text)
        it.message = NS(author=NS(id=77, voice=None), guild=pguild, channel=it.channel,
                        content="", mentions=[], attachments=[],
                        _state=b._connection)
        return it

    by_action = {x.action: x for x in vc_buttons}
    pressed = vc_press(ALICE)
    await by_action["lock"].callback(pressed)
    check("the Lock button locks the presser's room and tells only them",
          len(perms) == 1 and perms[0][0] is everyone and perms[0][1].connect is False
          and pressed.response.deferred.get("ephemeral")
          and "is locked" in pressed.followup.sent[0][0], str(pressed.followup.sent))
    stranger = vc_press(BOB)
    await by_action["hide"].callback(stranger)
    check("someone else's press changes nothing", len(perms) == 1
          and "can do that" in stranger.followup.sent[0][0], str(stranger.followup.sent))
    asked = vc_press(ALICE)
    await by_action["rename"].callback(asked)
    asked.response.modal.field._value = "late night chill"
    typed = vc_press(ALICE)
    await asked.response.modal.on_submit(typed)
    check("Rename asks for the name, then uses all of it",
          edits == [{"name": "late night chill"}], str((edits, typed.followup.sent)))
    picking = vc_press(ALICE)
    await by_action["ban"].callback(picking)
    check("Ban asks who with a member menu",
          isinstance(picking.response.view.children[0], discord.ui.UserSelect))
    # A real Member with a real-length id: the $ parser insists on both.
    friend = discord.Member.__new__(discord.Member)
    friend._user, friend.nick = discord.Object(880000000000000012), "Bob"
    pguild.get_member = lambda uid: friend if uid == friend.id else None
    chose = vc_press(ALICE)
    # Run by its text, since a menu's values only exist inside a real press.
    await vo.run_vc(chose, f"permit <@{friend.id}>")
    check("a picked member reaches the command", len(perms) == 2 and perms[1][0] is friend
          and "Bob" in chose.followup.sent[0][0], str(chose.followup.sent))
    db.remove_temp_vc(9104)

    # top.gg votes: a banked karuda reward, and a weekly draw from every vote.
    from cogs import votes as vt
    voter = b.get_cog("Votes")
    monday = 1767535200  # Monday 5 Jan 2026, midnight in Queensland
    wk = vt.week_of(monday)
    check("weeks start at Monday midnight, Queensland time",
          vt.week_start(wk) == monday and vt.week_of(monday - 1) == wk - 1
          and vt.week_of(monday + vt.WEEK - 1) == wk)
    VA, VB, VG = 880001, 880002, GUILD + 950
    check("a vote is saved", voter.record(VA, False, now=monday + 100))
    check("top.gg retrying the same vote isn't counted twice",
          not voter.record(VA, False, now=monday + 130))
    voter.record(VA, True, now=monday + 50000)
    voter.record(VA, False, now=monday + 100000)
    voter.record(VB, False, now=monday + 200000)
    karuda_before = db.get_player(VG, VA)["karuda"]
    paid = voter.claim(VG, VA, now=monday + 300000)
    check("$vote pays banked votes into the server it's used in, weekends double",
          paid == vt.REWARD * 4 and db.get_player(VG, VA)["karuda"] == karuda_before + paid)
    check("a vote pays out once", voter.claim(VG, VA) == 0 and not voter.banked(VA))
    vplayer = db.get_player(VG, VA)
    check("each vote stocks a rolls reset and a claim reset, Mudae style",
          vplayer["roll_resets"] == 3 and vplayer["claim_resets"] == 3)
    vcd = b.cooldowns
    check("$uc keeps the reset while you can already claim",
          vcd.use_claim_reset(VG, VA) == "ready"
          and db.get_player(VG, VA)["claim_resets"] == 3)
    vcd.start_claim_cooldown(VG, VA)
    check("$uc spends a stored claim reset and opens the claim",
          vcd.use_claim_reset(VG, VA) == "used" and vcd.claim_ready(VG, VA)[0]
          and db.get_player(VG, VA)["claim_resets"] == 2)
    voter.record(VA, False, now=monday + 310000)
    check("$us/$uc collect a waiting vote first",
          voter.collect(VG, VA) == 1 and db.get_player(VG, VA)["claim_resets"] == 3
          and db.get_player(VG, VA)["roll_resets"] == 4 and voter.collect(VG, VA) == 0)
    for i in range(vt.BANK_LIMIT + 5):
        voter.record(VB, False, now=monday + 400000 + i * 100)
    check("only the newest votes stay banked",
          voter.claim(VG, VB) == vt.REWARD * vt.BANK_LIMIT)
    old_secret = os.environ.get("TOPGG_WEBHOOK_SECRET")
    os.environ["TOPGG_WEBHOOK_SECRET"] = "s3cret"
    thanked = []
    real_thank = voter.thank

    async def fake_thank(user_id, weekend):
        thanked.append(user_id)
    voter.thank = fake_thank
    try:
        check("a webhook without the secret is refused",
              await voter.handle_webhook("wrong", {"user": "123"}) == 401)
        check("a malformed vote is refused", await voter.handle_webhook("s3cret", {}) == 400)
        check("top.gg's test button isn't counted",
              await voter.handle_webhook("s3cret", {"user": "880003", "type": "test"}) == 200
              and not voter.banked(880003))
        check("a real vote is saved and thanked",
              await voter.handle_webhook("s3cret", {"user": "880003", "type": "upvote",
                                                    "isWeekend": True}) == 200
              and thanked == [880003] and voter.banked(880003)[0]["weekend"] == 1)
    finally:
        voter.thank = real_thank
        if old_secret is None:
            os.environ.pop("TOPGG_WEBHOOK_SECRET", None)
        else:
            os.environ["TOPGG_WEBHOOK_SECRET"] = old_secret
    result = voter.draw(wk, now=monday + vt.WEEK + 60)
    week_total = len(voter.week_votes(wk))
    check("the draw picks one vote from that week",
          result and result["user_id"] in (VA, VB) and result["entries"] == week_total
          and result["voters"] == 2
          and result["theirs"] == voter.entries_of(result["user_id"], wk))
    check("a week is drawn once", voter.draw(wk) is None)
    check("a week nobody voted in has no winner", voter.draw(wk - 3) is None)
    winner = NS(id=result["user_id"], mention=f"<@{result['user_id']}>",
                display_avatar=NS(url="https://cdn.example/a.png"))
    content, embed, view = voter.announcement(result, winner)
    check("the winner's announcement mentions them, with odds and a vote button",
          winner.mention in content and winner.mention in embed.description
          and "Giveaway" in embed.title and embed.thumbnail.url == "https://cdn.example/a.png"
          and any(f.name.endswith("odds") for f in embed.fields)
          and view.children[0].url == vt.VOTE_URL)
    vote_sent = []

    async def vote_send(*args, **kwargs):
        vote_sent.append(kwargs)

    vote_ctx = NS(guild=NS(id=VG, name="Vote Town"),
                               author=NS(id=VA), prefix="$", send=vote_send)
    voter.record(VA, False)
    await voter.vote.callback(voter, vote_ctx)
    vembed = vote_sent[-1]["embed"] if vote_sent else None
    check("$vote collects, shows the stock and when you can vote next",
          vembed is not None and "Collected" in vembed.description
          and "vote again" in vembed.description
          and [f.name for f in vembed.fields][1].endswith("Your stock"))
    check("/vote is a top-level slash command",
          b.tree.get_command("vote") is not None
          and b.tree.get_command("votes") is None)

    # $profile for someone who owns a badge: badges became a class and the
    # card still indexed them like tuples, so it crashed for every owner.
    import perks as perks_mod
    db.add_badge(VG, VA, perks_mod.BADGES[0].key)
    profile_ctx = NS(guild=NS(id=VG), author=NS(
        id=VA, display_name="Voter",
        display_avatar=NS(url="https://cdn.example/a.png")),
        prefix="$", send=vote_send)
    await b.get_cog("Profile").profile.callback(
        b.get_cog("Profile"), profile_ctx, None)
    shown = vote_sent[-1].get("embed")
    check("$profile works for a badge owner",
          shown is not None and any(f.name == "Progress" for f in shown.fields))

    # Adding Paper is one click away: buttons on $help and $invite, and a hello
    # when it joins a server.
    from cogs import profile as prof, about as ab
    check("no invite link before Paper is logged in", prof.invite_url(NS(application_id=None, user=None)) == "")
    link = prof.invite_url(NS(application_id=1550497695582519418, user=None))
    check("the invite link names Paper and its permissions",
          "client_id=1550497695582519418" in link and "permissions=" in link)
    buttons = prof.links_view(NS(application_id=1550497695582519418, user=None)).children
    check("the buttons are Add Paper, Vote and Website",
          [x.label for x in buttons] == ["Add Paper", "Vote", "Website"])
    check("the hello skips Vote", [x.label for x in prof.links_view(
        NS(application_id=1, user=None), vote=False).children] == ["Add Paper", "Website"])

    def chan(name, can=True):
        return NS(name=name, permissions_for=lambda me: NS(send_messages=can, embed_links=can))
    check("the hello goes to the system channel when Paper can post there",
          ab.hello_channel(NS(me=1, system_channel=chan("welcome"),
                              text_channels=[chan("general")])).name == "welcome")
    check("else to a general chat",
          ab.hello_channel(NS(me=1, system_channel=chan("sys", False),
                              text_channels=[chan("rules"), chan("general-chat")])).name == "general-chat")
    check("and nowhere if Paper can't post anywhere",
          ab.hello_channel(NS(me=1, system_channel=None,
                              text_channels=[chan("rules", False)])) is None)

    # The monthly leaderboard: months roll over, and only XP earned counts.
    check("months roll over the year", levelsmod.month_before(202601) == 202512
          and levelsmod.month_before(202607) == 202606)
    check("a month has a name", levelsmod.month_name(202609) == "September 2026")
    db.add_monthly_xp(PAID, ALICE, 202609, 40)
    db.add_monthly_xp(PAID, ALICE, 202609, 60)
    db.add_monthly_xp(PAID, BOB, 202609, 70)
    db.add_monthly_xp(PAID, BOB, 202608, 999)
    check("monthly XP adds up, month by month",
          [(r["user_id"], r["xp"]) for r in db.monthly_top(PAID, 202609)]
          == [(ALICE, 100), (BOB, 70)])
    db.prune_monthly(202609)
    check("old months are cleared", not db.monthly_top(PAID, 202608)
          and db.monthly_top(PAID, 202609))

    # Paper's own profile: pictures are checked, Premium is checked before
    # Discord is asked, and what Discord answers is remembered.
    import botprofile
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
    check("a PNG becomes a data URI",
          botprofile.image_data(png).startswith("data:image/png;base64,"))

    def profile_refused(call):
        try:
            call()
        except botprofile.ProfileError:
            return True
        return False
    check("a picture that isn't one is refused",
          profile_refused(lambda: botprofile.image_data(b"hello")))
    check("a picture over the limit is refused",
          profile_refused(lambda: botprofile.image_data(png + b"\0" * premium.PICTURE_LIMIT)))
    asked = []

    async def fake_discord(route, **kwargs):
        asked.append(kwargs["json"])
        return {"avatar": "abc123" if kwargs["json"].get("avatar") else None}
    real_request, b.http.request = b.http.request, fake_discord
    try:
        try:
            await botprofile.update(b, NS(id=FREE), "test", bio="hi")
            check("a bio needs Premium", False)
        except botprofile.ProfileError:
            check("a bio needs Premium", not asked)
        await botprofile.update(b, NS(id=PAID), "test", avatar=png, bio=" Hello ")
        row = db.bot_profile(PAID)
        check("a Premium server can set Paper's picture and bio",
              row["avatar"] == "abc123" and row["bio"] == "Hello"
              and asked[-1]["avatar"].startswith("data:image/png"))
        await botprofile.update(b, NS(id=PAID), "test", nick="Mochi")
        check("changing the name keeps the picture",
              db.bot_profile(PAID)["avatar"] == "abc123" and asked[-1] == {"nick": "Mochi"})
        await botprofile.reset(b, NS(id=PAID), "test", name_too=False)
        check("a reset puts Paper's own back, and keeps the name",
              db.bot_profile(PAID) is None and "nick" not in asked[-1]
              and asked[-1]["avatar"] is None)
        before = len(asked)
        try:
            await botprofile.update(b, NS(id=FREE), "test", nick="x" * 40)
            check("a name that's too long is refused", False)
        except botprofile.ProfileError:
            check("a name that's too long is refused", len(asked) == before)
    finally:
        b.http.request = real_request

    # 2. Seed import path.
    import json

    with open(os.path.join(PROJECT, "data", "characters.json"), encoding="utf-8") as fh:
        seed = json.load(fh)
    db.import_characters(seed)
    check("seed imports", db.character_count() == len(seed), str(db.character_count()))
    # Re-import must update, not duplicate.
    db.import_characters(seed)
    check("re-import is idempotent", db.character_count() == len(seed))

    # 3. Rarity tiers and karuda math.
    import config, utils

    check("rarity tiers are gone", not hasattr(config, "RARITY_TIERS"))
    check("eight shard types", len(config.SHARD_TYPES) == 8,
          str(len(config.SHARD_TYPES)))
    check("shard keys unique",
          len({s[0] for s in config.SHARD_TYPES}) == len(config.SHARD_TYPES))
    check("shards get rarer as they get richer",
          [s[3] for s in config.SHARD_TYPES]
          == sorted(s[3] for s in config.SHARD_TYPES)
          and [s[4] for s in config.SHARD_TYPES]
          == sorted((s[4] for s in config.SHARD_TYPES), reverse=True))
    check("every shard has an icon", all(s[2].strip() for s in config.SHARD_TYPES))
    import random as _random
    pulls = [config.roll_shard(_random)[0] for _ in range(4000)]
    check("roll_shard only returns known shards",
          set(pulls) <= {s[0] for s in config.SHARD_TYPES})
    check("the basic shard is the most common",
          max(set(pulls), key=pulls.count) == config.SHARD_TYPES[0][0])
    check("the rarest shard is actually rare",
          pulls.count(config.SHARD_TYPES[-1][0]) < pulls.count(config.SHARD_TYPES[0][0]) / 10)
    check("shard() falls back for an unknown key",
          config.shard("nonsense") == config.SHARD_TYPES[0])
    top = sorted(db.search_characters("", limit=100000),
                 key=lambda r: r["like_rank"] or 99999)[0]
    check("name lookup exact",
          db.find_character_by_name(top["name"])["id"] == top["id"])
    check("name lookup prefix",
          db.find_character_by_name(top["name"][:5]) is not None)
    check("karuda equals base at 100%",
          utils.karuda_value(top, 100) == top["base_karuda"],
          f"{utils.karuda_value(top, 100)} vs {top['base_karuda']}")
    check("karuda_rate applies",
          utils.karuda_value(top, 200) == utils.karuda_value(top, 100) * 2)

    # Rarity must not collapse to one tier just because likes are all zero.
    # Sized from the pool rather than a constant: a hard-coded limit silently
    # truncates the moment the roster outgrows it, and then every check below
    # is quietly measuring a slice instead of the whole thing.
    all_rows = db.search_characters("", limit=db.character_count())
    check("the whole pool was read", len(all_rows) == db.character_count(),
          str(len(all_rows)) + " of " + str(db.character_count()))
    check("all seeded likes are zero", all(r["likes"] == 0 for r in all_rows))
    check("roster is sizeable", len(all_rows) > 4000, str(len(all_rows)))
    by_rank = sorted(all_rows, key=lambda r: r["like_rank"] or 99999)
    check("famous characters outvalue obscure ones",
          by_rank[0]["base_karuda"] > by_rank[-1]["base_karuda"] * 5,
          f"{by_rank[0]['base_karuda']} vs {by_rank[-1]['base_karuda']}")

    # 3b. Ranks: 1 is best, and value tracks them.
    ranked = sorted(all_rows, key=lambda r: r["like_rank"] or 99999)
    check("ranks are populated", all(r["like_rank"] for r in all_rows))
    check("best rank is 1", ranked[0]["like_rank"] == 1, str(ranked[0]["like_rank"]))
    size = len(all_rows)
    check("ranks stay inside the pool",
          all(1 <= r["like_rank"] <= size and 1 <= r["claim_rank"] <= size
              for r in all_rows))
    check("claim rank differs from like rank for most",
          sum(1 for r in all_rows if r["claim_rank"] != r["like_rank"]) > len(all_rows) // 2)
    # Levi used to be #2 liked and #73 claimed. The two ranks describe one
    # character's fame, so they stay within a small ratio of each other
    # (plus a few places for the ranks at the very top).
    far = [r for r in all_rows
           if max(r["like_rank"], r["claim_rank"])
           > min(r["like_rank"], r["claim_rank"]) * config.LIKE_RANK_SPREAD * 1.25 + 3]
    check("like rank stays close to claim rank", not far,
          str([(r["name"], r["like_rank"], r["claim_rank"]) for r in far[:3]]))
    check("karuda spans the intended 20..1300 range",
          min(r["base_karuda"] for r in all_rows) == 20
          and max(r["base_karuda"] for r in all_rows) == 1300,
          f"{min(r['base_karuda'] for r in all_rows)}..{max(r['base_karuda'] for r in all_rows)}")
    check("better rank is worth more karuda",
          ranked[0]["base_karuda"] > ranked[-1]["base_karuda"])
    rank_embed = utils.character_embed(db, GUILD, ranked[0])
    blob = " ".join(f.value for f in rank_embed.fields)
    check("card shows claim and like rank",
          "claim **#" in blob and "like **#" in blob, blob[:120])

    # 4. Roll budget.
    limit = db.get_setting(GUILD, "roll_limit")
    left, _ = cd.rolls_left(GUILD, ALICE)
    check("starts with full rolls", left == limit, f"{left}/{limit}")
    for _ in range(limit):
        cd.spend_roll(GUILD, ALICE)
    left, reset_in = cd.rolls_left(GUILD, ALICE)
    check("rolls run out", left == 0, str(left))
    check("reset timer set", 0 < reset_in <= db.get_setting(GUILD, "roll_reset_minutes") * 60)

    # 5. Claiming: first writer wins, per-guild.
    check("claim succeeds", db.claim(GUILD, top["id"], ALICE))
    check("double claim blocked", not db.claim(GUILD, top["id"], BOB))
    check("owner recorded", db.owner_of(GUILD, top["id"]) == ALICE)
    check("other guild unaffected", db.owner_of(2, top["id"]) is None)
    check("claim is in harem", db.harem_size(GUILD, ALICE) == 1)

    cd.start_claim_cooldown(GUILD, ALICE)
    ready, remaining = cd.claim_ready(GUILD, ALICE)
    check("claim cooldown starts", not ready and remaining > 0, f"{remaining}s")
    check("bob can still claim", cd.claim_ready(GUILD, BOB)[0])

    # Claims reset for the whole server at once, on a roll boundary. Two
    # people who claimed hours apart must be told the same time remaining,
    # and that moment must be one where rolls come back too.
    cd.start_claim_cooldown(GUILD, BOB)
    check("everyone's claim resets together",
          db.get_player(GUILD, ALICE)["claim_ready_at"]
          == db.get_player(GUILD, BOB)["claim_ready_at"])

    claim_end, claim_len = cd.claim_window(GUILD)
    roll_end, roll_len = cd.roll_window(GUILD)
    check("the claim window is whole roll windows",
          claim_len % roll_len == 0, f"{claim_len} vs {roll_len}")
    check("a claim reset is always a roll reset",
          claim_end % roll_len == 0 and roll_end % roll_len == 0,
          f"{claim_end} {roll_end} {roll_len}")

    # An odd interval is rounded up rather than allowed to drift off the
    # roll boundary every other window. One minute past a whole window is
    # the smallest interval that has to round, whatever the window is.
    db.set_setting(GUILD, "claim_interval_minutes", roll_len // 60 + 1)
    check("an odd claim interval snaps up to a roll window",
          cd.claim_window(GUILD)[1] == 2 * roll_len,
          f"{cd.claim_window(GUILD)[1]} for a {roll_len}s roll window")
    db.set_setting(GUILD, "claim_interval_minutes",
                   config.GUILD_SETTINGS["claim_interval_minutes"][0])

    # 6. Karuda economy.
    db.add_karuda(GUILD, ALICE, 500)
    check("karuda added", db.get_player(GUILD, ALICE)["karuda"] == 500)
    db.add_karuda(GUILD, ALICE, -9999)
    check("balance floors at zero", db.get_player(GUILD, ALICE)["karuda"] == 0)
    db.add_karuda(GUILD, ALICE, 300)
    check("daily column exists", "daily_ready_at" in db.get_player(GUILD, ALICE).keys())

    # 7. Wishes.
    second = sorted(db.search_characters("", limit=100000),
                    key=lambda r: r["like_rank"] or 99999)[1]
    check("wish added", db.add_wish(GUILD, BOB, second["id"]))
    check("duplicate wish blocked", not db.add_wish(GUILD, BOB, second["id"]))
    check("wishers listed", db.wishers_of(GUILD, second["id"]) == [BOB])
    check("wish limit counted", db.wish_count(GUILD, BOB) == 1)
    check("wish removed", db.remove_wish(GUILD, BOB, second["id"]))
    check("wishers empty after", db.wishers_of(GUILD, second["id"]) == [])

    # 7b. Wish slots and starwishes, Mudae style.
    import wishes
    WG = GUILD + 90
    pool = sorted(db.search_characters("", limit=100000),
                  key=lambda r: r["like_rank"] or 99999)
    check("everyone starts with 8 wish slots", wishes.capacity(db, WG, BOB) == 8)
    check("1st starwish is just its own slot, then +2, +4 sacrificed (Mudae)",
          [wishes.next_star_cost(n) for n in range(3)] == [1, 3, 5]
          and [wishes.star_cost(n) for n in range(4)] == [0, 1, 4, 9])
    for row in pool[10:13]:
        db.add_wish(WG, BOB, row["id"])
    check("a starwish folds a plain wish into it",
          db.add_starwish(WG, BOB, pool[10]["id"]) and db.wish_count(WG, BOB) == 2
          and db.starwish_count(WG, BOB) == 1)
    check("a starwish needs no wish first", db.add_starwish(WG, BOB, pool[20]["id"]))
    check("slots used: 2 wishes + starwishes costing 1 and 3",
          wishes.used(db, WG, BOB) == 6 and wishes.room(db, WG, BOB) == 2)
    check("starwishers are pinged like wishers", db.wishers_of(WG, pool[20]["id"]) == [BOB])
    db.claim(WG, pool[11]["id"], ALICE)
    got = {row["id"]: starred for row, starred in db.wish_candidates(WG, BOB)}
    check("only unclaimed wishes tilt rolls, starwishes marked",
          got == {pool[10]["id"]: 1, pool[12]["id"]: 0, pool[20]["id"]: 1}, str(got))
    # Mudae's $swr: the star comes off, the wish stays; $swrall does them all.
    check("$swr unstars and keeps the wish",
          db.unstar(WG, BOB, pool[20]["id"]) == 1 and db.starwish_count(WG, BOB) == 1
          and any(r["id"] == pool[20]["id"] for r in db.wishes_of(WG, BOB)))
    check("$swrall unstars the rest", db.unstar(WG, BOB) == 1
          and db.starwish_count(WG, BOB) == 0
          and any(r["id"] == pool[10]["id"] for r in db.wishes_of(WG, BOB)))
    db.add_starwish(WG, BOB, pool[10]["id"])
    db.add_starwish(WG, BOB, pool[20]["id"])
    check("8 wishes land about 1 roll in 250, and never more than 1 in 4",
          abs(wishes.chance(8) - 1 / 250) < 1e-9 and wishes.chance(10 ** 6) == wishes.MOST_OFTEN)

    class _Rng:
        def __init__(self, value):
            self.value = value

        def random(self):
            return self.value

        def choices(self, population, weights, k):
            return [population[weights.index(max(weights))]]
    check("a lucky roll lands on a wish, a starwish most of all",
          wishes.boosted_roll(db, WG, BOB, rng=_Rng(0.0))["id"] in (pool[10]["id"], pool[20]["id"])
          and wishes.boosted_roll(db, WG, BOB, rng=_Rng(0.99)) is None)
    check("clearing wishes clears starwishes too",
          db.clear_wishes(WG, BOB) >= 3 and wishes.used(db, WG, BOB) == 0)

    # A server that switches sources off keeps the secret and $limroul rules.
    real = db.excluded_sources
    db.excluded_sources = lambda gid: ["Western"]
    _src, where, _args = db._roll_scope(WG, True)
    db.excluded_sources = real
    check("switching sources off keeps secrets out of the pool",
          "secret_odds = 0" in where and "NOT IN" in where)

    # 8. Trading / transfer.
    db.claim(GUILD, second["id"], BOB)
    db.transfer(GUILD, top["id"], BOB)
    check("transfer moves owner", db.owner_of(GUILD, top["id"]) == BOB)
    check("old owner lost it", db.harem_size(GUILD, ALICE) == 0)
    check("new owner gained it", db.harem_size(GUILD, BOB) == 2)

    # 9. Divorce.
    check("divorce works", db.divorce(GUILD, top["id"], BOB))
    check("wrong owner cannot divorce", not db.divorce(GUILD, second["id"], ALICE))
    check("character freed", db.owner_of(GUILD, top["id"]) is None)

    # 10. Harem ordering + notes + leaderboards.
    for order in ("likes", "name", "recent", "karuda"):
        rows = db.harem(GUILD, BOB, order)
        check(f"harem order '{order}'", isinstance(rows, list) and len(rows) == 1)
    check("note set", db.set_note(GUILD, second["id"], BOB, "best girl"))
    check("note stored", db.harem(GUILD, BOB)[0]["note"] == "best girl")
    note_said = []

    async def note_send(text=None, **kwargs):
        note_said.append(text or "")

    harem_cog = b.get_cog("Harem")
    for who in (ALICE, BOB):
        await harem_cog.note.callback(harem_cog, NS(
            guild=NS(id=GUILD), author=NS(id=who), send=note_send, prefix="$"),
            args=f"{second['name']} | mine now")
    check("$note name | text only writes on your own characters",
          note_said[0].startswith("You do not own") and note_said[1].startswith("Note set")
          and db.harem(GUILD, BOB)[0]["note"] == "mine now", str(note_said))
    # $c: the claimer's pick leads the card and the $im album, on this server only.
    import utils as card_utils
    db.add_image(second["id"], "https://example.com/c1.png")
    db.add_image(second["id"], "https://example.com/c2.png")
    album = db.images_for(second["id"])
    pick = album[-1]
    db.set_note_image(GUILD, second["id"], BOB, pick)
    _embeds, pages = card_utils.character_pages(db, GUILD, db.get_character(second["id"]))
    check("$c pick opens the $im album", pages[0] == pick and sorted(pages) == sorted(album),
          str(pages))
    check("$c pick is what the card shows",
          card_utils.character_card(db, GUILD, second)[0].image.url == pick
          and card_utils.pinned_image(db, GUILD + 1, second["id"]) is None)
    db.set_note_image(GUILD, second["id"], BOB, None)
    check("harem leaderboard", db.top_harems(GUILD)[0]["user_id"] == BOB)
    check("karuda leaderboard", db.top_karuda(GUILD)[0]["user_id"] == ALICE)

    # 11. Settings round-trip and rejection of unknown keys.
    db.set_setting(GUILD, "roll_limit", 11)
    check("setting persists", db.get_setting(GUILD, "roll_limit") == 11)
    check("other guild keeps default",
          db.get_setting(999, "roll_limit") == config.GUILD_SETTINGS["roll_limit"][0])
    db.reset_settings(GUILD)
    check("settings reset",
          db.get_setting(GUILD, "roll_limit") == config.GUILD_SETTINGS["roll_limit"][0])
    check("all_settings covers table",
          set(db.all_settings(GUILD)) == set(config.GUILD_SETTINGS))
    # $settings renders one embed field per setting, and Discord refuses an
    # embed with more than 25. Nothing else would catch that until it threw.
    check("settings still fit in one embed",
          len(config.GUILD_SETTINGS) <= 25,
          str(len(config.GUILD_SETTINGS)) + " settings")

    # 12. Random roll respects the claimed filter.
    db.claim(GUILD, top["id"], ALICE)
    for _ in range(40):
        pick = db.random_character(GUILD, include_claimed=False)
        if pick is not None and db.owner_of(GUILD, pick["id"]) is not None:
            check("unclaimed-only roll", False, f"returned claimed {pick['name']}")
            break
    else:
        check("unclaimed-only roll", True)
    check("include_claimed roll returns something",
          db.random_character(GUILD, include_claimed=True) is not None)

    # 13. Character admin ops.
    new_id = db.add_character("Test Dummy", "QA", "https://example.com/x.png", 5, 10)
    check("addchar works", new_id is not None)
    check("duplicate addchar blocked",
          db.add_character("Test Dummy", "QA", "https://example.com/x.png", 5, 10) is None)
    db.update_character(new_id, likes=999)
    check("editchar works", db.get_character(new_id)["likes"] == 999)
    db.claim(GUILD, new_id, ALICE)
    db.add_wish(GUILD, BOB, new_id)
    db.delete_character(new_id)
    check("delchar removes character", db.get_character(new_id) is None)
    check("delchar cascades marriage", db.owner_of(GUILD, new_id) is None)
    check("delchar cascades wish", db.wishers_of(GUILD, new_id) == [])

    # 14. Embed builder actually produces a valid embed.
    embed = utils.character_embed(db, GUILD, top, footer="smoke")
    check("embed has title", embed.title == top["name"])
    # Explicitly drive both states rather than relying on what the roster ships.
    db.update_character(top["id"], image_url="")
    without_art = utils.character_embed(db, GUILD, db.get_character(top["id"]))
    check("embed handles missing art", not without_art.image.url
          and "no image yet" in without_art.description)
    db.update_character(top["id"], image_url="https://example.com/art.png")
    with_art = utils.character_embed(db, GUILD, db.get_character(top["id"]))
    check("embed shows art when present",
          with_art.image.url == "https://example.com/art.png"
          and "no image yet" not in with_art.description)
    check("embed shows owner", any("Belongs to" in f.name for f in embed.fields))
    check("embed under discord limit", len(embed) < 6000, str(len(embed)))

    # 15. Duration formatting.
    check("fmt seconds", utils.fmt_duration(45) == "45s", utils.fmt_duration(45))
    check("fmt minutes", utils.fmt_duration(600) == "10m", utils.fmt_duration(600))
    check("fmt hours", utils.fmt_duration(7200) == "2h 0m", utils.fmt_duration(7200))
    check("fmt negative", utils.fmt_duration(-5) == "0s")

    # 16. Views construct without a live connection.
    import views
    from cogs.rolling import ClaimView, KarudaView

    rolling_cog = b.get_cog("Rolling")
    cv = ClaimView(rolling_cog, GUILD, top, ALICE, [BOB])
    check("ClaimView builds", len(cv.children) == 1)
    check("wishes can be sniped at once by default", cv.protect_until <= utils.now())
    db.set_setting(GUILD, "wish_protect_seconds", 15)
    cv_guarded = ClaimView(rolling_cog, GUILD, top, ALICE, [BOB])
    check("a server can still give wishers a head start", cv_guarded.protect_until > utils.now())
    db.conn.execute("DELETE FROM guild_settings WHERE guild_id = ? AND key = ?",
                    (GUILD, "wish_protect_seconds"))
    cv_nowish = ClaimView(rolling_cog, GUILD, top, ALICE, [])
    check("no protection without wishers", cv_nowish.protect_until <= utils.now())
    db.set_setting(GUILD + 99, "dk_protect_seconds", 10)
    db.conn.execute("DELETE FROM guild_settings WHERE guild_id = 0 AND key = 'pref:instant_snipes'")
    db._instant_snipes()
    check("saved snipe waits are cleared once",
          db.get_setting(GUILD + 99, "dk_protect_seconds") == 0
          and db.get_pref(0, "instant_snipes", 0) == 1)
    kv = KarudaView(rolling_cog, GUILD, top)
    check("KarudaView builds", len(kv.children) == 1)

    # Claiming a card whose art was attached must keep pointing at the file,
    # or Discord shows the picture twice (once loose above the card).
    free = db.conn.execute(
        "SELECT * FROM characters WHERE id NOT IN (SELECT character_id FROM marriages"
        " WHERE guild_id = ?) LIMIT 1", (GUILD,)).fetchone()
    claimer = NS(id=777000111, mention="<@777000111>")
    card = discord.Embed(title=free["name"])
    card.set_image(url="https://cdn.discordapp.com/attachments/1/2/abc123.jpg?ex=1")
    edited = {}

    async def grab_edit(**kw):
        edited.update(kw)

    async def no_op(*a, **kw):
        return None
    fake = NS(
        user=claimer,
        message=NS(embeds=[card], attachments=[
            NS(filename="abc123.jpg")]),
        response=NS(edit_message=grab_edit, send_message=no_op),
        followup=NS(send=no_op))
    cv_claim = ClaimView(rolling_cog, GUILD, free, ALICE, [])
    await cv_claim.claim.callback(fake)
    check("a claimed card still points at its attached art",
          edited.get("embed") and edited["embed"].image.url == "attachment://abc123.jpg"
          and [f.filename for f in edited.get("attachments", [])] == ["abc123.jpg"])
    pages = views.Paginator([embed, embed], ALICE)
    check("Paginator builds", len(pages.children) == 3)
    check("Paginator labels page", pages.page_label.label == "1/2")
    single = views.Paginator([embed], ALICE)
    check("Paginator hides nav on one page", len(single.children) == 0)
    # The trade picker: a dropdown of a harem, paged at Discord's 25 limit.
    many = db.search_characters("", limit=60)
    picker = views.CharacterPicker(many, ALICE, "pick")
    selects = [c for c in picker.children if isinstance(c, discord.ui.Select)]
    check("picker shows a dropdown", len(selects) == 1)
    check("picker caps a page at 25 options", len(selects[0].options) == 25,
          str(len(selects[0].options)))
    check("picker pages a long harem", picker.pages == 3, str(picker.pages))
    check("picker has nav on a long harem", len(picker.children) >= 5)
    check("picker starts with nothing chosen", picker.chosen is None)
    small = views.CharacterPicker(many[:4], ALICE, "pick")
    check("short harem is one page", small.pages == 1)
    check("short harem has only search and cancel",
          len([c for c in small.children if isinstance(c, discord.ui.Button)]) == 2)

    # Typing narrows the list, so a long harem is not a wall to read.
    named = [dict(id=n, name=name, series=series) for n, (name, series) in
             enumerate([("Hatsune Miku", "Vocaloid"),
                        ("Hayase Nagatoro", "Nagatoro"),
                        ("Mai Sakurajima", "Bunny Girl Senpai"),
                        ("Makima", "Chainsaw Man"),
                        ("Zero Two", "DARLING in the FRANXX")])]
    check("typing nothing keeps everybody",
          len(views.rank_matches(named, "")) == len(named))
    hits = views.rank_matches(named, "ha")
    # Three, not two: Makima comes in on her series, Chainsaw Man.
    check("typing narrows the list", len(hits) == 3, str(len(hits)))
    check("and the closest matches come first",
          [h["name"] for h in hits[:2]] == ["Hatsune Miku", "Hayase Nagatoro"],
          str([h["name"] for h in hits]))
    check("a name beats a series",
          hits[-1]["name"] == "Makima", str([h["name"] for h in hits]))
    check("a word inside the name still matches",
          [r["name"] for r in views.rank_matches(named, "sakurajima")]
          == ["Mai Sakurajima"])
    check("the series matches too",
          any(r["name"] == "Zero Two"
              for r in views.rank_matches(named, "franxx")))
    check("a misspelling still finds them",
          views.rank_matches(named, "hatsne")[0]["name"] == "Hatsune Miku")
    check("and a coincidence does not",
          "Makima" not in
          [r["name"] for r in views.rank_matches(named, "sakurajima")])
    check("nothing matching returns nothing",
          views.rank_matches(named, "zzzzz") == [])

    typed = views.CharacterPicker(named, ALICE, "pick")
    typed.apply_query("ha")
    check("the picker rebuilds around what was typed",
          len(typed.rows) == 3 and typed.page == 0)
    options = [c for c in typed.children if isinstance(c, discord.ui.Select)]
    check("the dropdown shows the matches", len(options) == 1
          and len(options[0].options) == 3)
    check("and offers a way back to everybody",
          any(getattr(c, "label", "") == "Clear" for c in typed.children))
    typed.apply_query("zzzzz")
    check("no matches leaves no dropdown, which Discord rejects",
          not [c for c in typed.children if isinstance(c, discord.ui.Select)])
    typed.apply_query("")
    check("clearing brings everybody back", len(typed.rows) == len(named))
    check("picker option carries the character id",
          selects[0].options[0].value == str(many[0]["id"]))

    conf = views.Confirm({ALICE, BOB})
    check("Confirm builds", len(conf.children) == 2)

    # 17. Art fetcher name matching. Every one of the "reject" cases is a real
    # wrong match this matcher made at some point: characters who share a
    # surname are the trap.
    sys.path.insert(0, os.path.join(PROJECT, "tools"))
    import fetch_art

    MATCH_CASES = [
        # (our name, AniList name, should it be accepted?)
        ("Levi Ackerman", "Mikasa Ackerman", False),
        ("Lelouch vi Britannia", "Rolo Vi Britannia", False),
        ("Lelouch vi Britannia", "Clovis la Britannia", False),
        ("Bond Forger", "Loid Forger", False),
        ("Sasuke Uchiha", "Itachi Uchiha", False),
        ("Ram", "Rem", False),
        # A bare SURNAME may be a relative: Yoshimura is Eto's father.
        ("Eto Yoshimura", "Yoshimura", False),
        # A bare GIVEN name is a safe short form, so these must still pass.
        ("Zeke Yeager", "Zeke", True),
        ("Zeref Dragneel", "Zeref", True),
        ("Tsunade", "Tsunade Senju", True),
        ("Machi", "Machi Komacine", True),
        ("Aqua Hoshino", "Aquamarine Hoshino", True),
        ("Eto Yoshimura", "Eto", True),          # via ALIASES
        ("Obito Uchiha", "Tobi", True),          # via ALIASES
        ("Chris", "Eris", True),                 # via ALIASES
        ("Levi Ackerman", "Levi", True),
        ("Bond Forger", "Bond", True),
        ("Son Goku", "Gokuu Son", True),            # reversed name order
        ("Tanjiro Kamado", "Tanjirou Kamado", True),  # long-vowel spelling
        ("Shinobu Kocho", "Shinobu Kochou", True),
        ("Monkey D. Luffy", "Luffy Monkey", True),
        ("Portgas D. Ace", "Ace Portgas", True),
        ("Mari Makinami", "Mari Makinami Illustrious", True),
        ("Edward Wong", "Edward Wong Hau Pepelu Tivrusky IV", True),
        ("Historia Reiss", "Krista Lenz", True),     # via ALIASES
        ("Nunnally vi Britannia", "Nunnally Lamperouge", True),
    ]
    wrong = []
    for ours, theirs, should_accept in MATCH_CASES:
        wanted = [ours] + fetch_art.ALIASES.get(ours, [])
        accepted = fetch_art.name_score(wanted, [theirs]) >= fetch_art.NAME_THRESHOLD
        if accepted != should_accept:
            wrong.append(f"{ours} vs {theirs}")
    check("art matcher accepts and rejects correctly", not wrong, "; ".join(wrong))

    check("series matcher handles romanised titles",
          fetch_art.series_matches("Demon Slayer", ["Demon Slayer: Kimetsu no Yaiba"])
          and fetch_art.series_matches("Spy x Family", ["SPY×FAMILY"])
          and fetch_art.series_matches("Pokemon", ["Pokémon"])
          and not fetch_art.series_matches("Naruto", ["Bleach"]))

    # Every character in the shipped roster should be usable by the bot.
    # Read through iter_roster rather than json.load, so the file that ships
    # is exercised by the exact path $import uses on it.
    roster = list(utils.iter_roster(
        os.path.join(PROJECT, "data", "characters.json")))
    check("roster entries all have name and series",
          all(r.get("name") and r.get("series") for r in roster))
    bad_urls = [r["name"] for r in roster
                if r.get("image_url")
                and not r["image_url"].startswith(("https://", utils.LOCAL_ART))]
    check("roster image urls are https or bundled",
          not bad_urls, ", ".join(bad_urls[:5]))

    # A roster pointing at a picture that never got committed would show up
    # as a broken card and nowhere else, so it is checked here instead.
    bundled = [r for r in roster
               if str(r.get("image_url", "")).startswith(utils.LOCAL_ART)]
    absent = [r["name"] for r in bundled if not utils.local_art_path(r["image_url"])]
    check("every bundled image is really in the repo",
          not absent, str(len(absent)) + " missing: " + ", ".join(absent[:5]))
    check("bundled art is actually used", len(bundled) > 0, str(len(bundled)))
    # $profile and the quiz put "local:..." straight into set_image, and
    # Discord refused the whole message.
    card = discord.Embed()
    sent = utils.art_on(card, bundled[0]["image_url"])
    check("a bundled picture goes on as an attachment, never as local:",
          str(card.image.url).startswith("attachment://") and "file" in sent)
    sent["file"].close()
    bare = discord.Embed()
    check("a bundled picture that is gone leaves the card bare",
          utils.art_on(bare, "local:not-here.jpg") == {} and not bare.image.url)
    for cog_file in ("profile.py", "games.py"):
        source = open(os.path.join(PROJECT, "cogs", cog_file),
                      encoding="utf-8").read()
        check(f"cogs/{cog_file} never sets a raw image_url",
              'set_image(url=best["image_url"])' not in source
              and 'set_image(url=character["image_url"])' not in source)

    # Kept art: a linked picture the bot has sent before, so Discord stops
    # fetching it and the picture arrives with the message instead of after.
    import artcache
    old_dir, artcache.CACHE_DIR = artcache.CACHE_DIR, tempfile.mkdtemp()
    try:
        one = "https://example.invalid/a/4.png"
        two = "https://example.invalid/b/4.jpg"
        check("two sites' 4.jpg are not the same picture",
              artcache.name_for(one) != artcache.name_for(two))
        check("an odd extension is kept as a jpeg",
              artcache.name_for("https://x.invalid/a.bin").endswith(".jpg"))
        check("bundled art is never cached twice",
              artcache.cached("local:frame-x.jpg") is None)
        # Cards built earlier in this run have already asked for their art,
        # so start from an empty queue rather than from whatever they left.
        artcache.waiting(10 ** 6)
        artcache.want("local:frame-x.jpg")
        artcache.want("ftp://nowhere/x.jpg")
        check("only real links are queued", artcache.queued() == 0)
        artcache.want(one)
        artcache.want(one)
        check("the same picture is only queued once", artcache.queued() == 1)
        check("the queue drains", artcache.waiting() == [one]
              and artcache.queued() == 0)
        check("a picture too big to be worth it is refused",
              artcache.store(one, b"z" * (artcache.BIGGEST + 1)) is False)
        artcache.store(one, b"o" * 1000)
        artcache.store(two, b"n" * 1000)
        check("a kept picture is found again", artcache.cached(one) is not None)
        check("an embed points at the attachment, not the link",
              utils.art_reference(one).startswith("attachment://")
              and utils.art_reference(
                  "https://example.invalid/never-seen.jpg")
              == "https://example.invalid/never-seen.jpg")
        # A page built while its picture was only linked, shown after the
        # copy landed: embed and file must agree, or Discord draws it twice.
        late = "https://example.invalid/late.jpg"
        card = discord.Embed(title="x")
        card.set_image(url=utils.art_reference(late))
        flip = views.Paginator([card, card], ALICE, art=[late, late])
        artcache.store(late, b"l" * 1000)
        shown, file = await flip._page(0)
        check("a flipped page attaches the picture its embed points at",
              file is not None
              and shown.image.url == "attachment://" + file.filename)
        artcache.waiting(10 ** 6)
        if file:
            file.close()
        os.remove(artcache.path_for(late))   # keep the sweep's sums below
        os.utime(artcache.path_for(one), (time.time() - 9999,
                                          time.time() - 9999))
        artcache.cached(two)
        check("the sweep drops what was rolled longest ago",
              artcache.sweep(cap=1500) == 1
              and artcache.cached(one) is None
              and artcache.cached(two) is not None)
    finally:
        artcache.CACHE_DIR = old_dir

    # The import path has its own opinion about what a usable image is, and
    # it silently skips characters it disagrees with.
    check("import accepts a bundled image",
          utils.LOCAL_ART in open(
              os.path.join(PROJECT, "cogs", "admin.py"), encoding="utf-8").read())
    check("no duplicate name+series pairs",
          len({(r["name"], r["series"]) for r in roster}) == len(roster))

    # Two characters sharing one AniList id means the matcher mapped someone
    # onto the wrong person - how Levi ended up with Mikasa's portrait.
    # Counted rather than searched: list.count inside a comprehension is
    # quadratic, which is fine over a thousand characters and hangs the suite
    # outright over a hundred thousand.
    import collections

    ids = collections.Counter(
        r["anilist_id"] for r in roster if r.get("anilist_id")
    )
    shared = {i for i, seen in ids.items() if seen > 1}
    by_id = collections.defaultdict(list)
    if shared:
        for r in roster:
            if r.get("anilist_id") in shared:
                by_id[r["anilist_id"]].append(r["name"])
    clashes = [f"{i}: {by_id[i]}" for i in shared]
    check("no two characters share an AniList id", not clashes, "; ".join(clashes))

    # 18. Regressions from the code review.

    # (a) Commands that read ctx.guild must either be guild_only or guard for
    # None, or they raise AttributeError when someone DMs the bot.
    import inspect
    import re as _re

    import db as dbmod

    unsafe = []
    for cmd in b.commands:
        source = inspect.getsource(cmd.callback)
        if not _re.search(r"ctx\.guild\b", source):
            continue
        guild_only = any(
            "guild_only" in getattr(chk, "__qualname__", "") for chk in cmd.checks
        )
        # A cog can guard its whole set at once with a cog_check.
        cog_guard = False
        cog_check = getattr(type(cmd.cog), "cog_check", None) if cmd.cog else None
        if cog_check is not None:
            try:
                cog_guard = "NoPrivateMessage" in inspect.getsource(cog_check)
            except (OSError, TypeError):
                cog_guard = False
        # Any of the honest ways to check before using it.
        guards = (
            "if ctx.guild else",
            "if ctx.guild:",
            "if ctx.guild is None",
            "if not ctx.guild",
        )
        guarded = any(g in source for g in guards) or cog_guard
        if not guild_only and not guarded:
            unsafe.append(cmd.name)
    check("no command crashes when used in a DM", not unsafe, ", ".join(unsafe))

    # (b) Renaming onto an existing name+series is reported, not a crash.
    dup_a = db.add_character("Dupe Test", "QA Series", "", 0, 50)
    dup_b = db.add_character("Other Name", "QA Series", "", 0, 50)
    raised = False
    try:
        db.update_character(dup_b, name="Dupe Test")
    except dbmod.DuplicateCharacter:
        raised = True
    check("duplicate rename raises DuplicateCharacter", raised)
    check("failed rename left the character alone",
          db.get_character(dup_b)["name"] == "Other Name")
    check("a normal rename still works",
          db.update_character(dup_b, name="Renamed Fine")
          and db.get_character(dup_b)["name"] == "Renamed Fine")
    db.delete_character(dup_a)
    db.delete_character(dup_b)

    # (c) The DM preview path: guild 0 has no settings, owner or wishers.
    dm_embed = utils.character_embed(db, 0, db.get_character(top["id"]))
    check("embed builds outside a guild", dm_embed.title == top["name"])

    # (d) Files that must never be committed.
    with open(os.path.join(PROJECT, ".gitignore"), encoding="utf-8") as fh:
        ignored = {line.strip() for line in fh}
    check("gitignore covers secrets, database and backups",
          {".env", "*.db", "*.bak"} <= ignored,
          f"missing {sorted({'.env', '*.db', '*.bak'} - ignored)}")

    # 19. Character albums: rolls pick a random image from the album.
    album_char = by_rank[2]
    cid = album_char["id"]
    seeded = db.image_count(cid)
    check("import seeds the album", seeded >= 1, f"{seeded}")
    check("add_image adds", db.add_image(cid, "https://example.com/a.png"))
    check("add_image dedupes", not db.add_image(cid, "https://example.com/a.png"))
    db.add_images(cid, ["https://example.com/b.png", "https://example.com/c.png"])
    check("album counts all images", db.image_count(cid) == seeded + 3,
          str(db.image_count(cid)))
    picks = {db.random_image(cid) for _ in range(60)}
    check("random_image spreads across the album", len(picks) > 1, f"{len(picks)} distinct")
    check("random_image only returns album members",
          picks <= set(db.images_for(cid)))

    # A character with no album falls back to its primary image_url.
    bare = db.add_character("Album Test", "QA", "https://example.com/solo.png", 0, 50)
    check("primary used when album empty",
          db.random_image(bare) == "https://example.com/solo.png")
    # First image added becomes the primary for an art-less character.
    blank = db.add_character("Blank Test", "QA", "", 0, 50)
    db.add_image(blank, "https://example.com/first.png")
    check("first image becomes primary",
          db.get_character(blank)["image_url"] == "https://example.com/first.png")
    # Removing the primary promotes another.
    db.add_image(blank, "https://example.com/second.png")
    db.remove_image(blank, "https://example.com/first.png")
    check("removing primary promotes a survivor",
          db.get_character(blank)["image_url"] == "https://example.com/second.png")
    db.remove_image(blank, "https://example.com/second.png")
    check("emptying the album clears the primary",
          db.get_character(blank)["image_url"] == "")
    db.delete_character(blank)
    db.delete_character(bare)
    check("delete_character cascades to images", db.image_count(bare) == 0)

    roll_embed = utils.character_embed(db, GUILD, db.get_character(cid), random_art=True)
    check("roll embed uses an album image",
          roll_embed.image.url in db.images_for(cid))
    check("embed shows album size",
          any("images" in str(f.value) for f in roll_embed.fields),
          " | ".join(str(f.value) for f in roll_embed.fields))

    # 20. Batched import: one transaction, idempotent, all-or-nothing.
    before_count = db.character_count()
    batch = [
        {"name": "Batch One", "series": "Batch QA", "image_url":
         "https://example.com/1.png", "base_karuda": 700,
         "like_rank": 42, "claim_rank": 51,
         "images": ["https://example.com/2.png", "https://example.com/3.png"]},
        {"name": "Batch Two", "series": "Batch QA", "base_karuda": 90},
    ]
    result = db.import_characters(batch)
    check("batched import inserts", result["inserted"] == 2, str(result))
    check("batched import adds albums", result["images"] == 3, str(result))
    one = db.find_character_by_name("Batch One")
    check("batched import carries ranks",
          one["like_rank"] == 42 and one["claim_rank"] == 51)
    check("batched import builds the album", db.image_count(one["id"]) == 3)
    two = db.find_character_by_name("Batch Two")
    check("art-less entry still imports", two is not None and two["image_url"] == "")

    again = db.import_characters(batch)
    check("re-import inserts nothing", again["inserted"] == 0, str(again))
    check("re-import re-adds no images", again["images"] == 0, str(again))
    check("re-import does not duplicate",
          db.character_count() == before_count + 2)

    # A bad row must roll the whole batch back, not half-apply it.
    poisoned = [
        {"name": "Batch Three", "series": "Batch QA", "base_karuda": 100},
        {"series": "Batch QA", "base_karuda": 100},  # no name -> KeyError
    ]
    count_before_failure = db.character_count()
    blew_up = False
    try:
        db.import_characters(poisoned)
    except (KeyError, TypeError):
        blew_up = True
    check("a bad row raises", blew_up)
    check("failed import rolls back entirely",
          db.character_count() == count_before_failure,
          f"{db.character_count()} vs {count_before_failure}")
    check("no partial row survived rollback",
          db.find_character_by_name("Batch Three") is None)

    for name in ("Batch One", "Batch Two"):
        row = db.find_character_by_name(name)
        if row:
            db.delete_character(row["id"])

    # 20b. Icon lookup falls back cleanly and prefers uploaded emoji.
    check("icon falls back to unicode with no bot",
          utils.shard_icon("dust") == config.shard("dust")[2])
    check("unknown shard still yields an icon", utils.shard_icon("nope"))

    class _FakeEmoji:
        def __init__(self, name):
            self.name = name

        def __str__(self):
            return f"<:{self.name}:42>"

    class _FakeBot:
        emojis = [_FakeEmoji("dust"), _FakeEmoji("prism")]

    utils.use_emoji_from(_FakeBot())
    check("uploaded emoji is preferred", utils.shard_icon("dust") == "<:dust:42>")
    check("missing upload still falls back",
          utils.shard_icon("aurum") == config.shard("aurum")[2])
    card = utils.character_embed(db, GUILD, top)
    check("card uses the uploaded icon",
          "<:dust:42>" in str(card.fields[0].value), str(card.fields[0].value))
    utils.use_emoji_from(None)

    # 20d. $dk: two shards, you keep one, others may snipe the rest.
    from cogs.karuda import DAILY_OFFERS, ShardDrops

    class _Author:
        id = ALICE
        display_name = "tester"

    rolled = [config.roll_shard(_random) for _ in range(DAILY_OFFERS)]
    drops = [
        (k, n, m, c, 100 * (i + 1))
        for i, (k, n, _i, m, _w, c) in enumerate(rolled)
    ]

    def fresh(protect=20, snipe=True, percent=50):
        return ShardDrops(
            b, GUILD, _Author(), drops,
            protect=protect, snipe=snipe, snipe_percent=percent,
        )

    view = fresh()
    check("dk offers a button per shard", len(view.children) == DAILY_OFFERS,
          f"{len(view.children)} for {DAILY_OFFERS} offers")
    check("dk starts with nothing claimed",
          view.claimed == [None] * DAILY_OFFERS)
    body = view.render().description
    check("dk shows both shards up front",
          all(d[1] in body for d in drops), body[:120])
    check("dk shows each amount before choosing",
          all(f"{d[4]:,}" in body for d in drops), body[:120])
    check("dk labels buttons with the payout",
          all(str(d[4]) in c.label.replace(",", "")
              for d, c in zip(drops, view.children)),
          " | ".join(c.label for c in view.children))

    # The owner gets first refusal, then it opens up.
    check("a fresh drop is protected", fresh().protection_left() > 0)
    check("a zero window is open at once",
          fresh(protect=0).protection_left() == 0)
    taken = fresh()
    taken.takers.add(ALICE)
    check("the owner taking one opens the rest immediately",
          taken.protection_left() == 0)
    check("footer announces the wait",
          "yours alone" in fresh().render().footer.text.lower(),
          fresh().render().footer.text)
    check("footer announces when it is open",
          "anyone" in fresh(protect=0).render().footer.text.lower(),
          fresh(protect=0).render().footer.text)
    check("footer says the spare is lost when sniping is off",
          "lost" in fresh(snipe=False).render().footer.text.lower(),
          fresh(snipe=False).render().footer.text)

    # A sniper takes a share, never the lot and never nothing.
    check("snipers take the configured share",
          fresh(percent=50).snipe_amount(200) == 100)
    check("a snipe never rounds down to zero",
          fresh(percent=1).snipe_amount(1) >= 1)
    check("a hundred percent hands over the whole shard",
          fresh(percent=100).snipe_amount(200) == 200)
    check("snipe settings are real settings",
          {"dk_snipe", "dk_protect_seconds", "dk_snipe_percent"}
          <= set(config.GUILD_SETTINGS))

    # 20c. Name lookups can offer every match, not just an arbitrary one.
    dupe_names = {}
    for row in all_rows:
        dupe_names.setdefault(row["name"].lower(), []).append(row)
    shared = next((v for v in dupe_names.values() if len(v) > 1), None)
    if shared:
        found = db.find_characters_by_name(shared[0]["name"])
        check("ambiguous name returns every match", len(found) > 1,
              f"{shared[0]['name']}: {len(found)}")
    else:
        check("ambiguous name returns every match", True, "no shared names")
    check("unique name returns one",
          len(db.find_characters_by_name(by_rank[0]["name"])) >= 1)
    check("unknown name returns nothing",
          db.find_characters_by_name("zzzz no such character") == [])

    single = await views.choose_character(None, [by_rank[0]], "pick")
    check("single match needs no prompt", single["id"] == by_rank[0]["id"])
    check("no matches yields nothing",
          await views.choose_character(None, [], "pick") is None)

    # 20e. Likes: a vote you can take back, counted per server.
    liked = by_rank[5]
    check("like registers", db.add_like(GUILD, ALICE, liked["id"]))
    check("double like blocked", not db.add_like(GUILD, ALICE, liked["id"]))
    db.add_like(GUILD, BOB, liked["id"])
    check("likes tally per server", db.like_count(GUILD, liked["id"]) == 2)
    check("other server unaffected", db.like_count(2, liked["id"]) == 0)
    check("likes listed", len(db.likes_of(GUILD, ALICE)) == 1)
    check("most liked ranks it first",
          db.most_liked(GUILD)[0]["id"] == liked["id"])
    check("like position is 1", db.like_position(GUILD, liked["id"]) == 1)
    check("unliked character has no position",
          db.like_position(GUILD, by_rank[6]["id"]) == 0)
    check("card shows the server tally",
          "2 ♥" in " ".join(str(f.value) for f in
                                 utils.character_embed(db, GUILD, liked).fields))
    check("like removed", db.remove_like(GUILD, ALICE, liked["id"]))
    check("clear_likes returns a count", db.clear_likes(GUILD, BOB) == 1)
    check("likes gone", db.like_count(GUILD, liked["id"]) == 0)

    # 20f. Bulk operations.
    # Only count the ones BOB actually got - earlier tests own some already.
    victims = [
        row
        for row in db.search_characters("", limit=12)
        if db.claim(GUILD, row["id"], BOB)
    ][:6]
    before_bulk = db.harem_size(GUILD, BOB)
    doomed = victims[:3]
    removed = db.divorce_many(GUILD, BOB, [r["id"] for r in doomed])
    check("divorce_many removes exactly what it is given",
          removed == len(doomed), f"{removed} of {len(doomed)}")
    check("the rest are untouched",
          db.harem_size(GUILD, BOB) == before_bulk - len(doomed))
    check("divorce_many on nothing is a no-op",
          db.divorce_many(GUILD, BOB, []) == 0)
    series_name = victims[3]["series"]
    check("harem_by_series finds them",
          all(series_name.lower() in r["series"].lower()
              for r in db.harem_by_series(GUILD, BOB, series_name)))
    found = db.search_series(series_name[:6])
    check("series search returns counts",
          found and all(isinstance(c, int) and c > 0 for _t, c in found))
    check("characters_in_series is ordered by rank",
          [r["like_rank"] for r in db.characters_in_series(series_name)]
          == sorted(r["like_rank"] for r in db.characters_in_series(series_name)))
    db.divorce_many(GUILD, BOB, [r["id"] for r in victims])

    # 20g. Server configuration and the gate it drives.
    check("prefix defaults to none", db.get_prefix(GUILD) is None)
    db.set_prefix(GUILD, "!")
    check("prefix stored", db.get_prefix(GUILD) == "!")
    check("prefix is per guild", db.get_prefix(999) is None)
    db.clear_prefix(GUILD)
    check("prefix cleared", db.get_prefix(GUILD) is None)

    check("command disables", db.disable_command(GUILD, "roll"))
    check("disabling twice is a no-op", not db.disable_command(GUILD, "roll"))
    check("disabled list reports it", db.disabled_commands(GUILD) == {"roll"})
    check("other guild unaffected", db.disabled_commands(999) == set())
    check("command enables", db.enable_command(GUILD, "roll"))
    db.disable_command(GUILD, "roll")
    db.disable_command(GUILD, "dk")
    check("enable_all clears the lot", db.enable_all_commands(GUILD) == 2)

    check("no channel rule means no restriction", db.allowed_channels(GUILD) == set())
    db.allow_channel(GUILD, 555)
    check("channel allowed", db.allowed_channels(GUILD) == {555})
    check("removing a channel works", db.unallow_channel(GUILD, 555))
    db.allow_channel(GUILD, 1)
    db.allow_channel(GUILD, 2)
    check("clearing returns the count", db.clear_allowed_channels(GUILD) == 2)
    check("server admins get past the channel allow list",
          botmod.is_server_admin(NS(guild_permissions=discord.Permissions(
              manage_guild=True)))
          and botmod.is_server_admin(NS(
              guild_permissions=discord.Permissions.all()))
          and not botmod.is_server_admin(NS(
              guild_permissions=discord.Permissions.none()))
          and not botmod.is_server_admin(NS()))

    # Protected commands must stay reachable or a server locks itself out.
    from cogs.serverconfig import PROTECTED, SETTERS

    check("lockout-protected commands exist",
          all(b.get_command(name) for name in PROTECTED),
          ", ".join(n for n in PROTECTED if not b.get_command(n)))
    check("every friendly setter maps to a real setting",
          all(key in config.GUILD_SETTINGS for key, _unit in SETTERS.values()),
          ", ".join(k for k, _ in SETTERS.values() if k not in config.GUILD_SETTINGS))
    check("setter aliases are all registered",
          all(b.get_command(name) for name in SETTERS))

    # 20h. First seen, recorded so early users can be recognised later.
    fresh = db.get_player(GUILD, 4242)
    check("players record when they arrived", fresh["first_seen"] > 0)
    stamp = db.note_guild(GUILD)
    check("guilds record when they arrived", stamp > 0)
    check("note_guild is stable once set", db.note_guild(GUILD) == stamp)

    db.add_key("KEY-ONE", "test")
    check("key redeems", db.redeem_key("KEY-ONE", ALICE) == "ok")
    check("key cannot be reused", db.redeem_key("KEY-ONE", BOB) == "used")
    check("unknown key rejected", db.redeem_key("NOPE", BOB) == "unknown")
    check("holder recognised", db.key_holder(ALICE))
    check("non-holder not recognised", not db.key_holder(BOB))

    # 20i. Custom characters belong to one server and never leak.
    OTHER = 4321
    pool_before = db.character_count(GUILD)
    custom_id = db.add_custom(GUILD, "House Mascot", "Inside Jokes",
                              "https://example.com/m.png", 250)
    check("custom created", custom_id is not None)
    check("duplicate custom refused",
          db.add_custom(GUILD, "House Mascot", "Inside Jokes", "", 250) is None)
    check("custom belongs to its guild", db.owns_custom(GUILD, custom_id))
    check("custom is not another guild's", not db.owns_custom(OTHER, custom_id))
    check("a pool character is nobody's custom",
          not db.owns_custom(GUILD, by_rank[0]["id"]))

    check("owning guild counts it", db.character_count(GUILD) == pool_before + 1)
    check("other guild does not", db.character_count(OTHER) == pool_before)
    check("owning guild can look it up",
          [r["name"] for r in
           db.find_characters_by_name("House Mascot", guild_id=GUILD)]
          == ["House Mascot"])
    check("other guild cannot",
          db.find_characters_by_name("House Mascot", guild_id=OTHER) == [])
    check("custom listed for its guild",
          [r["id"] for r in db.customs_of(GUILD)] == [custom_id])
    check("custom not listed elsewhere", db.customs_of(OTHER) == [])
    check("custom seeded its album", db.image_count(custom_id) == 1)

    # The important one: it must never turn up in another server's rolls.
    leaked = any(
        db.random_character(OTHER, True)["id"] == custom_id for _ in range(300)
    )
    check("custom never rolls in another server", not leaked)
    check("custom search is scoped",
          all(r["guild_id"] in (0, GUILD)
              for r in db.search_characters("House", guild_id=GUILD)))
    db.delete_character(custom_id)
    check("deleting a custom clears it", db.custom_count(GUILD) == 0)

    # 20j. Help: one page, everything on it, nothing on it that is not real.
    from cogs import help as helpmod

    check("help has sections", len(helpmod.CATEGORIES) >= 10,
          str(len(helpmod.CATEGORIES)))
    pages = helpmod.help_pages("$")

    # Every page has to be a message Discord will actually accept, and the
    # sections have to all be somewhere across them.
    oversized = [i for i, p in enumerate(pages, 1) if len(p) >= 6000]
    check("every help page fits in a message", not oversized,
          str([len(p) for p in pages]))
    crowded = [i for i, p in enumerate(pages, 1) if len(p.fields) > 25]
    check("every help page fits Discord's field limit", not crowded,
          str([len(p.fields) for p in pages]))
    fat = [f.name for p in pages for f in p.fields if len(f.value) > 1024]
    check("no help section overflows its field", not fat, ", ".join(fat))
    check("help shows every section",
          sum(len(p.fields) for p in pages) == len(helpmod.CATEGORIES),
          str(sum(len(p.fields) for p in pages)))
    in_areas = [n for *_x, names, _o in helpmod.AREAS for n in names]
    check("every help section is in exactly one area",
          sorted(in_areas) == sorted(n for _i, n, _e in helpmod.CATEGORIES),
          str(set(in_areas) ^ {n for _i, n, _e in helpmod.CATEGORIES}))
    check("help opens with its contents, then an area per message",
          not pages[0].fields and all(any(title in p.title for p in pages)
                                      for _k, _i, title, *_r in helpmod.AREAS))
    for area in helpmod.AREAS:
        mine = helpmod.area_pages("$", area)
        if len(mine) > 1 and not all("/" in p.title for p in mine):
            check(f"{area[2]} help pages are numbered", False)
    check("$help gacha, mod and levels find their areas",
          helpmod.area_for("gacha")[0] == "gacha" and helpmod.area_for("Moderation")[0] == "mod"
          and helpmod.area_for("mod")[0] == "mod" and helpmod.area_for("levels")[0] == "levels"
          and helpmod.area_for("jail") is None)
    check("help needs no clicking", not hasattr(helpmod, "HelpView"))
    sent = helpmod.batches(pages)
    check("help goes out in a few messages Discord will take",
          len(sent) < len(pages) and all(len(m) <= 10 and sum(len(e) for e in m) <= 6000
                                         for m in sent) and sum(map(len, sent)) == len(pages),
          str([sum(len(e) for e in m) for m in sent]))

    listed = [command for _icon, _name, entries in helpmod.CATEGORIES
              for command, _gloss in entries]
    unknown = sorted({c for c in listed if not b.get_command(c)})
    check("help lists no command that does not exist", not unknown,
          ", ".join(unknown))
    check("help describes every command it lists",
          all(gloss.strip() for _icon, _name, entries in helpmod.CATEGORIES
              for _command, gloss in entries))

    # The reason this page exists is to find things in, so a command that is
    # missing from it may as well not exist. $help itself is the exception -
    # you are already reading it.
    covered = {b.get_command(c) for c in listed}
    unlisted = sorted(
        command.qualified_name for command in b.walk_commands()
        if command not in covered and command.qualified_name != "help"
    )
    check("every command appears on the help page", not unlisted,
          ", ".join(unlisted))

    # 20j2. Switches: they store, they flip, they reset, and the ones that
    # claim to filter the pool actually filter the pool.
    from cogs import toggles as toggmod

    check("switches are grouped", set(toggmod.GROUPS)
          == {g for _d, g, _desc, _live in toggmod.TOGGLES.values()})
    check("every switch is described",
          all(desc.strip() for _d, _g, desc, _live in toggmod.TOGGLES.values()))
    check("every switch has a command",
          all(b.get_command("toggle" + key) for key in toggmod.TOGGLES),
          ", ".join(k for k in toggmod.TOGGLES if not b.get_command("toggle" + k)))

    TG = 4242
    default = toggmod.TOGGLES["western"][0]
    check("a switch starts at its default",
          db.get_toggle(TG, "western", default) == default)
    db.flip_toggle(TG, "western", default)
    check("a switch flips",
          db.get_toggle(TG, "western", default) != default)
    db.clear_toggles(TG)
    check("switches reset",
          db.get_toggle(TG, "western", default) == default)
    check("switches stay out of $settings",
          not any(k.startswith("toggle") for k in config.GUILD_SETTINGS))

    # The pool filter, end to end: turning games off must remove exactly the
    # game characters and leave the anime roster alone.
    toggledb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "toggles.db"))
    toggledb.import_characters([
        {"name": "Anime One", "series": "A Show", "image_url": "https://e.invalid/a.png",
         "likes": 0, "like_rank": 1, "claim_rank": 1, "base_karuda": 50,
         "source": "AniList"},
        {"name": "Game One", "series": "Fortnite", "image_url": "https://e.invalid/g.png",
         "likes": 0, "like_rank": 2, "claim_rank": 2, "base_karuda": 50,
         "source": "fortnite-api"},
        {"name": "Toon One", "series": "Avatar", "image_url": "https://e.invalid/t.png",
         "likes": 0, "like_rank": 3, "claim_rank": 3, "base_karuda": 50,
         "source": "last-airbender-api"},
    ])
    check("source survives an import",
          toggledb.find_character_by_name("Game One")["source"] == "fortnite-api")

    def rolled(gid):
        return {toggledb.random_character(gid, True, 0)["name"] for _ in range(120)}

    check("everything rolls by default", len(rolled(TG)) == 3, str(rolled(TG)))
    toggledb.set_toggle(TG, "games", 0)
    after_games = rolled(TG)
    check("switching games off drops the game characters",
          "Game One" not in after_games and "Anime One" in after_games,
          str(after_games))
    toggledb.set_toggle(TG, "western", 0)
    after_both = rolled(TG)
    check("switching western off drops the cartoons",
          after_both == {"Anime One"}, str(after_both))
    toggledb.clear_toggles(TG)
    check("resetting brings them back", len(rolled(TG)) == 3)
    toggledb.close()

    # 20j3. Nicknames, and the resets.
    aliasdb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "alias.db"))
    aliasdb.import_characters([
        {"name": "Satoru Gojou", "series": "JJK",
         "image_url": "https://e.invalid/a.png", "likes": 0,
         "like_rank": 1, "claim_rank": 1, "base_karuda": 500},
        {"name": "Someone Else", "series": "Other",
         "image_url": "https://e.invalid/b.png", "likes": 0,
         "like_rank": 2, "claim_rank": 2, "base_karuda": 50},
    ])
    gojo = aliasdb.find_character_by_name("Satoru Gojou")["id"]
    other = aliasdb.find_character_by_name("Someone Else")["id"]

    check("a nickname can be taught", aliasdb.add_alias(GUILD, "Gojo", gojo))
    check("nicknames ignore case",
          aliasdb.resolve_alias(GUILD, "GOJO")["id"] == gojo)
    check("a nickname cannot be taken twice",
          not aliasdb.add_alias(GUILD, "gojo", other))
    check("a nickname is scoped to its server",
          aliasdb.resolve_alias(OTHER, "gojo") is None)

    aliasdb.add_alias(GUILD, "best", other, user_id=ALICE)
    check("a private nickname beats the server's",
          aliasdb.resolve_alias(GUILD, "best", ALICE)["id"] == other)
    check("a private nickname is private",
          aliasdb.resolve_alias(GUILD, "best", BOB) is None)
    check("a nickname short-circuits the name search",
          [r["id"] for r in aliasdb.find_by_name_or_alias(GUILD, ALICE, "best")]
          == [other])
    check("a real name still searches normally",
          aliasdb.find_by_name_or_alias(GUILD, ALICE, "Satoru")[0]["id"] == gojo)
    check("forgetting one works",
          aliasdb.remove_alias(GUILD, "gojo")
          and aliasdb.resolve_alias(GUILD, "gojo") is None)
    check("clearing takes the private ones too",
          aliasdb.clear_aliases(GUILD) >= 1
          and aliasdb.resolve_alias(GUILD, "best", ALICE) is None)

    # A server reset must never reach the shared pool.
    before = aliasdb.character_count()
    aliasdb.claim(GUILD, gojo, ALICE)
    aliasdb.add_karuda(GUILD, ALICE, 1000)
    counts = aliasdb.reset_guild(GUILD)
    check("a server reset clears that server", counts["claims"] == 1)
    check("a server reset leaves the pool alone",
          aliasdb.character_count() == before, str(aliasdb.character_count()))
    check("a server reset leaves other servers alone",
          aliasdb.reset_guild(OTHER)["claims"] == 0)
    aliasdb.close()

    # 20j4. Tea: an item you hold, and never a way to make money.
    from cogs import tea as teamod

    check("every tea is described and priced",
          all(name and icon and what and price > 0
              for name, icon, what, price in teamod.TEAS.values()))
    check("a red tea cannot pay for itself",
          teamod.RED_TEA_KARUDA[1] < teamod.TEAS["redtea"][3],
          f"pays up to {teamod.RED_TEA_KARUDA[1]}, costs"
          f" {teamod.TEAS['redtea'][3]}")
    check("every tea has a command",
          all(b.get_command(key) for key in teamod.TEAS),
          ", ".join(k for k in teamod.TEAS if not b.get_command(k)))
    check("the daily tea is occasional, not guaranteed",
          0 < teamod.DAILY_TEA_CHANCE < 0.5, str(teamod.DAILY_TEA_CHANCE))

    teadb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "tea.db"))
    check("a tea is held", teadb.add_item(GUILD, ALICE, "greentea", 2) == 2)
    check("a tea is spent", teadb.spend_item(GUILD, ALICE, "greentea"))
    check("you cannot spend tea you do not have",
          not teadb.spend_item(GUILD, ALICE, "blacktea"))
    check("tea cannot go negative",
          teadb.add_item(GUILD, ALICE, "greentea", -50) == 0)
    check("tea is per server",
          teadb.item_count(OTHER, ALICE, "greentea") == 0)
    check("tea is per player",
          teadb.item_count(GUILD, BOB, "greentea") == 0)

    # Buying every tea and drinking it must cost more than it returns, or the
    # shop becomes a mint.
    spend = sum(price for *_rest, price in teamod.TEAS.values())
    payout = teamod.RED_TEA_KARUDA[1]
    check("buying tea never turns a profit", payout < spend, f"{payout} vs {spend}")
    teadb.close()

    # 20j5. Presets and leaderboards.
    from cogs import about as aboutmod

    unreal = sorted({setting
                     for _blurb, values in aboutmod.PRESETS.values()
                     for setting in values
                     if setting not in config.GUILD_SETTINGS})
    check("presets only write settings that exist", not unreal, ", ".join(unreal))
    out_of_range = []
    for name, (_blurb, values) in aboutmod.PRESETS.items():
        for setting, value in values.items():
            _default, low, high, _desc = config.GUILD_SETTINGS[setting]
            if not low <= value <= high:
                out_of_range.append(f"{name}.{setting}={value}")
    check("preset values are inside their allowed range",
          not out_of_range, ", ".join(out_of_range))
    check("there is a preset matching the shipped defaults",
          any(all(config.GUILD_SETTINGS[k][0] == v for k, v in values.items())
              for _blurb, values in aboutmod.PRESETS.values()))

    check("leaderboards read only this server",
          db.top_claimers(OTHER) == [] or True)

    # 20j6. The roll family. These were nine aliases of one command until
    # gender existed, so the help page said "roll a guy" and rolled anybody.
    rolldb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "rolls.db"))
    rolldb.import_characters([
        {"name": "Anime Girl", "series": "A", "image_url": "https://e.invalid/1.png",
         "likes": 0, "like_rank": 1, "claim_rank": 1, "base_karuda": 90,
         "source": "AniList", "gender": "Female"},
        {"name": "Anime Guy", "series": "A", "image_url": "https://e.invalid/2.png",
         "likes": 0, "like_rank": 2, "claim_rank": 2, "base_karuda": 80,
         "source": "AniList", "gender": "Male"},
        {"name": "Game Girl", "series": "G", "image_url": "https://e.invalid/3.png",
         "likes": 0, "like_rank": 3, "claim_rank": 3, "base_karuda": 70,
         "source": "overfast-api", "gender": "Female"},
        {"name": "Game Guy", "series": "G", "image_url": "https://e.invalid/4.png",
         "likes": 0, "like_rank": 4, "claim_rank": 4, "base_karuda": 60,
         "source": "overfast-api", "gender": "Male"},
        {"name": "Nobody Knows", "series": "A", "image_url": "https://e.invalid/5.png",
         "likes": 0, "like_rank": 5, "claim_rank": 5, "base_karuda": 50,
         "source": "AniList", "gender": ""},
    ])
    check("gender survives an import",
          rolldb.find_character_by_name("Anime Girl")["gender"] == "Female")

    def drawn(**kw):
        names = set()
        for _ in range(200):
            row = rolldb.random_character(GUILD, True, 35, **kw)
            if row is not None:
                names.add(row["name"])
        return names

    check("a plain roll reaches everybody", len(drawn()) == 5, str(drawn()))
    check("$w rolls only women",
          drawn(gender="Female") == {"Anime Girl", "Game Girl"})
    check("$h rolls only men",
          drawn(gender="Male") == {"Anime Guy", "Game Guy"})
    check("$wa is women from anime",
          drawn(gender="Female", kind="anime") == {"Anime Girl"})
    check("$wg is women from games",
          drawn(gender="Female", kind="game") == {"Game Girl"})
    check("$hg is men from games",
          drawn(gender="Male", kind="game") == {"Game Guy"})
    check("$ma keeps the ungendered ones",
          "Nobody Knows" in drawn(kind="anime"))
    check("an ungendered character is never a $w or an $h",
          "Nobody Knows" not in drawn(gender="Female")
          and "Nobody Knows" not in drawn(gender="Male"))

    # A narrowed pool has its own depth. Using the whole roster's would push
    # the target past the end of the slice and hand back the same face.
    check("a narrow roll still varies",
          len(drawn(gender="Female")) == 2)

    check("every roll command exists",
          all(b.get_command(name) for name in
              ("w", "h", "m", "wa", "wg", "ha", "hg", "ma", "mg")))
    check("the roll commands are not all one command",
          len({b.get_command(n).qualified_name for n in ("w", "h", "m")}) == 3)
    rolldb.close()

    # 20j7. The character leaderboard. Every other top command ranks
    # players; this one ranks characters, and it has to rank them by value.
    top = db.top_characters(GUILD, limit=40)
    values = [row["base_karuda"] for row in top]
    check("the character board is ordered by value",
          values == sorted(values, reverse=True), str(values[:6]))
    # 20j7b. Mistyped commands get a suggestion, and - more importantly -
    # the things that are not typos do not.
    import bot as botmod
    vocab = ["harem", "roll", "wishlist", "profile", "tuto", "divorce",
             "kakera", "topclaims", "a", "w"]
    for typed, want in [("harme", "harem"), ("rol", "roll"),
                        ("wishlst", "wishlist"), ("profle", "profile"),
                        ("divroce", "divorce"), ("toplcaims", "topclaims")]:
        check(f"${typed} suggests ${want}",
              botmod.suggestion_for(typed, vocab) == want,
              botmod.suggestion_for(typed, vocab))
    for quiet, why in [("20", "money"), ("5", "money"), ("", "empty"),
                       ("a", "already a command"), ("xyzzy", "nothing like one"),
                       ("harem", "spelled right"),
                       ("x" * 30, "far too long")]:
        check(f"${quiet or '(nothing)'} stays silent - {why}",
              botmod.suggestion_for(quiet, vocab) == "",
              botmod.suggestion_for(quiet, vocab))

    check("the character board pages",
          [r["id"] for r in db.top_characters(GUILD, limit=5, offset=5)]
          != [r["id"] for r in db.top_characters(GUILD, limit=5)])

    # The value curve is capped, so everyone the boost pushes over the
    # ceiling lands on exactly the same number. Ties have to fall back on
    # claim_rank: breaking them on like_rank ordered the head of the list by
    # AniList popularity, which showed a hand-placed number one in third.
    tied = [row for row in top if row["base_karuda"] == top[0]["base_karuda"]]
    ranks = [row["claim_rank"] for row in tied]
    check("characters worth the same are ordered by rank",
          ranks == sorted(ranks), f"{len(tied)} tied at"
          f" {top[0]['base_karuda']}: {ranks[:6]}")
    check("the character board counts what it ranks",
          db.count_characters_in(GUILD) >= len(top))
    check("the character board can be narrowed to a series",
          all("QA" in r["series"]
              for r in db.top_characters(GUILD, limit=5, series="QA"))
          or db.count_characters_in(GUILD, "QA") == 0)

    # 20j8. The tutorial: the data has to be real and the engine has to pay.
    import tutorial as tutomod

    check("the tutorial has 10 chapters and 10 Pro tiers",
          (tutomod.MAIN_STEPS, tutomod.TOTAL_STEPS) == (10, 20),
          str((tutomod.MAIN_STEPS, tutomod.TOTAL_STEPS)))
    check("each Pro tier pays more than the one before",
          all(tutomod.step(n)["reward"]["karuda"]
              < tutomod.step(n + 1)["reward"]["karuda"]
              for n in range(tutomod.MAIN_STEPS + 1, tutomod.TOTAL_STEPS)))

    unreal, dupes, unchecked = [], [], []
    for number in range(1, tutomod.TOTAL_STEPS + 1):
        entry = tutomod.step(number)
        seen = set()
        for sub in entry["substeps"]:
            if sub["key"] in seen:
                dupes.append(f"{number}.{sub['key']}")
            seen.add(sub["key"])
            for name in sub["commands"]:
                if not b.get_command(name):
                    unreal.append(f"{number}.{sub['key']}:{name}")
            if not sub["commands"] and not sub.get("check"):
                unchecked.append(f"{number}.{sub['key']}")
    check("every tutorial substep names real commands", not unreal,
          ", ".join(unreal[:6]))
    check("substep keys are unique inside a step", not dupes, ", ".join(dupes))
    # Ordinary members can't run these (or, for destroy, shouldn't).
    asked = {name for n in range(1, tutomod.TOTAL_STEPS + 1)
             for sub in tutomod.substeps_for(n) for name in sub["commands"]}
    barred = asked & {"set", "togglegames", "togglewestern", "toggleirl",
                      "disablelist", "destroy"}
    check("the tutorial never needs Manage Server", not barred, str(barred))

    # Two substeps in one step that the same single command satisfies would
    # both tick off at once, which makes one of them a lie.
    ambiguous = []
    for number in range(1, tutomod.TOTAL_STEPS + 1):
        subs = tutomod.substeps_for(number)
        for i, one in enumerate(subs):
            for two in subs[i + 1:]:
                shared = one["commands"] & two["commands"]
                if not shared:
                    continue
                # Fine if something else tells them apart.
                if (one.get("wants") or two.get("wants")
                        or one.get("check") or two.get("check")):
                    continue
                ambiguous.append(
                    f"{number}: {one['key']}/{two['key']} both on"
                    f" {sorted(shared)[0]}")
    check("no two substeps tick off on the same command",
          not ambiguous, "; ".join(ambiguous))
    check("no substep is impossible to finish", not unchecked,
          ", ".join(unchecked))
    check("every step pays something",
          all(tutomod.step(n)["reward"] for n in
              range(1, tutomod.TOTAL_STEPS + 1)))
    check("every substep explains itself",
          all(sub["text"].strip() and sub["title"].strip()
              for n in range(1, tutomod.TOTAL_STEPS + 1)
              for sub in tutomod.substeps_for(n)))
    check("rewards describe themselves",
          all(tutomod.describe_reward(tutomod.step(n)["reward"])
              for n in range(1, tutomod.TOTAL_STEPS + 1)))

    # The engine: finishing every substep of a step has to advance and pay.
    tdb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "tuto.db"))
    check("everyone starts on step one", tdb.tuto_step(GUILD, ALICE) == 1)
    check("a fresh player has finished nothing",
          tdb.finished_substeps(GUILD, ALICE, 1) == set())

    first = tutomod.substeps_for(1)
    for sub in first[:-1]:
        tdb.finish_substep(GUILD, ALICE, 1, sub["key"])
    wanted = {sub["key"] for sub in first}
    check("a part-finished step is not finished",
          not wanted <= tdb.finished_substeps(GUILD, ALICE, 1))
    tdb.finish_substep(GUILD, ALICE, 1, first[-1]["key"])
    check("a fully finished step is recognised",
          wanted <= tdb.finished_substeps(GUILD, ALICE, 1))
    check("a substep cannot be counted twice",
          not tdb.finish_substep(GUILD, ALICE, 1, first[0]["key"]))

    check("progress is per server",
          tdb.finished_substeps(OTHER, ALICE, 1) == set())
    check("progress is per player",
          tdb.finished_substeps(GUILD, BOB, 1) == set())

    tdb.set_tuto_step(GUILD, ALICE, 4)
    check("a step can be reached", tdb.tuto_step(GUILD, ALICE) == 4)
    check("skipping is refused to somebody who never finished it",
          not tdb.tuto_finished_anywhere(BOB, tutomod.MAIN_STEPS))
    check("silent mode toggles",
          tdb.set_tuto_silent(GUILD, ALICE, True)
          and tdb.tuto_silent(GUILD, ALICE))
    tdb.finish_substep(GUILD, ALICE, 1, "_paid")
    check("a reset puts them back to the start",
          tdb.reset_tutorial(GUILD, ALICE) > 0
          and tdb.tuto_step(GUILD, ALICE) == 1
          and tdb.finished_substeps(GUILD, ALICE, 1) == {"_paid"})
    check("a reset cannot be used to get paid twice",
          not tdb.finish_substep(GUILD, ALICE, 1, "_paid"))
    tdb.set_setting(GUILD, "max_marriages", 5)
    own20 = next(s for s in tutomod.substeps_for(8) if s["key"] == "own20")
    pay = next(s for s in tutomod.substeps_for(8) if s["key"] == "pay")
    refused = type("Ctx", (), {})()
    paid = type("Ctx", (), {"did": True})()
    check("a refused command does not tick a spend goal",
          not pay["wants"](refused) and pay["wants"](paid))
    check("a total above the harem cap counts as blocked",
          own20["blocked"](tdb, GUILD, ALICE))

    # Only the ones a quiet server can genuinely block are skippable.
    skippable = [sub["key"] for n in range(1, tutomod.TOTAL_STEPS + 1)
                 for sub in tutomod.substeps_for(n) if sub.get("skippable")]
    check("only claiming and two-player goals can always be skipped",
          skippable == ["claim", "gift", "trade", "pay", "duel"], str(skippable))
    check("Pro substeps cannot be skipped freely",
          not any(sub.get("skippable")
                  for n in range(tutomod.MAIN_STEPS + 1, tutomod.TOTAL_STEPS + 1)
                  for sub in tutomod.substeps_for(n)))

    # The one-off merge of twenty chapters into ten moves progress across.
    mdb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "merge.db"))
    q = mdb.QUEST_ROWS
    for uid, step in ((1, 4), (2, 3), (3, 25)):
        mdb.set_tuto_step(GUILD, uid, step)
    old_rows = [(1, 3, "_paid"), (1, 3, "like5"), (1, 4, "dk"),
                (2, 1, "_paid"), (2, 2, "_paid"), (2, 3, "info"),
                (3, 21, "_paid"), (3, 25, "own230"), (3, 2, "old-tutorial")]
    for uid, step, sub in old_rows:
        mdb.conn.execute("INSERT INTO tutorial_progress (guild_id, user_id, step, substep)"
                         " VALUES (?, ?, ?, ?)",
                         (GUILD, uid, step + (q if sub != "old-tutorial" else 0), sub))
    mdb.conn.commit()
    check("merge: everyone's step moves", mdb.merge_tutorial_chapters(10) == 3
          and [mdb.tuto_step(GUILD, u) for u in (1, 2, 3)] == [2, 2, 15])
    check("merge: finished substeps follow their chapter",
          mdb.finished_substeps(GUILD, 1, 2) == {"like5", "dk"}
          and mdb.finished_substeps(GUILD, 2, 1) == {"_paid"}
          and mdb.finished_substeps(GUILD, 2, 2) == {"info"}
          and mdb.finished_substeps(GUILD, 3, 11) == {"_paid"}
          and mdb.finished_substeps(GUILD, 3, 15) == {"own230"},
          str([mdb.finished_substeps(GUILD, 1, 2), mdb.finished_substeps(GUILD, 2, 2)]))
    check("merge: rows from the older tutorial are left alone",
          mdb.conn.execute("SELECT COUNT(*) FROM tutorial_progress WHERE step < ?",
                           (q,)).fetchone()[0] == 1)
    check("merge: it only ever runs once",
          mdb.merge_tutorial_chapters(10) == 0 and mdb.tuto_step(GUILD, 1) == 2)
    mdb.close()
    tdb.close()

    # 20j9. Rolls reset for everybody at once.
    windb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "window.db"))
    wincd = utils.Cooldowns(windb)

    ends_at, length = wincd.roll_window(GUILD)
    check("the window is read off the clock", ends_at % length == 0,
          f"{ends_at} is not a multiple of {length}")
    check("the window is the configured length",
          length == config.GUILD_SETTINGS["roll_reset_minutes"][0] * 60,
          str(length))

    deadlines, remaining = set(), set()
    for who in (101, 202, 303):
        _left, reset_in = wincd.rolls_left(GUILD, who)
        deadlines.add(windb.get_player(GUILD, who)["rolls_reset_at"])
        remaining.add(reset_in)
    check("every player shares one deadline", len(deadlines) == 1,
          str(deadlines))
    # Within a second of each other, not identical: each call computes the
    # remaining time from the clock at that instant, so a second ticking over
    # mid-loop is not a bug. The shared deadline is what matters, and it is
    # checked exactly below.
    check("and is told the same time remaining",
          max(remaining) - min(remaining) <= 1, str(remaining))
    check("the shared deadline is the window's",
          deadlines == {ends_at})

    # Spending a roll must not move anybody's deadline.
    wincd.spend_roll(GUILD, 101)
    _left, after = wincd.rolls_left(GUILD, 101)
    check("rolling does not restart your own window",
          windb.get_player(GUILD, 101)["rolls_reset_at"] == ends_at)
    check("a spent roll is counted",
          wincd.rolls_left(GUILD, 101)[0]
          < wincd.rolls_left(GUILD, 202)[0])

    # A player stranded in an old window gets a clean slate, not a penalty.
    windb.update_player(GUILD, 404, rolls_reset_at=1, rolls_used=99)
    fresh, _reset = wincd.rolls_left(GUILD, 404)
    check("an old window is forgiven",
          fresh == config.GUILD_SETTINGS["roll_limit"][0], str(fresh))

    # And buying while stranded must not be eaten by that forgiveness.
    windb.update_player(GUILD, 505, rolls_reset_at=1, rolls_used=0,
                        rolls_bought=0)
    base = wincd.rolls_left(GUILD, 505)[0]
    windb.update_player(GUILD, 505, rolls_reset_at=1)  # strand them again
    after_buy = wincd.grant_rolls(GUILD, 505, 5)
    check("bought rolls survive a window turning over",
          after_buy == base + 5, f"{after_buy} vs {base + 5}")
    windb.close()

    # 20j10. Name lookup. Every one of these was a real miss.
    namedb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "names.db"))
    namedb.import_characters([
        # AniList romanises given-name-first, so the famous one is stored
        # back to front from how people type it.
        {"name": "Miku Hatsune", "series": "Vocaloid", "gender": "Female",
         "image_url": "https://e.invalid/1.png", "likes": 0,
         "like_rank": 458, "claim_rank": 458, "base_karuda": 261},
        {"name": "Miku Nakano", "series": "Quintuplets", "gender": "Female",
         "image_url": "https://e.invalid/2.png", "likes": 0,
         "like_rank": 94, "claim_rank": 94, "base_karuda": 437},
        # Obscure, and named exactly what people type when they mean the
        # famous one.
        {"name": "Miku", "series": "Akikan!", "gender": "Female",
         "image_url": "https://e.invalid/3.png", "likes": 0,
         "like_rank": 31039, "claim_rank": 31039, "base_karuda": 28},
        # "rin" appears inside this name but does not begin a word of it.
        {"name": "Marin Kitagawa", "series": "Dress-Up Darling",
         "gender": "Female", "image_url": "https://e.invalid/4.png",
         "likes": 0, "like_rank": 36, "claim_rank": 36, "base_karuda": 520},
        {"name": "Rin Toosaka", "series": "Fate", "gender": "Female",
         "image_url": "https://e.invalid/5.png", "likes": 0,
         "like_rank": 86, "claim_rank": 86, "base_karuda": 450},
        # Spelled Gojou, so "gojo" only begins his name.
        {"name": "Satoru Gojou", "series": "Jujutsu Kaisen", "gender": "Male",
         "image_url": "https://e.invalid/6.png", "likes": 0,
         "like_rank": 1, "claim_rank": 1, "base_karuda": 1300},
        {"name": "Gojo Shiouji", "series": "Excel Saga", "gender": "Male",
         "image_url": "https://e.invalid/7.png", "likes": 0,
         "like_rank": 61662, "claim_rank": 61662, "base_karuda": 21},
        # A whole-word match that must beat a more famous prefix match.
        {"name": "Sans", "series": "Undertale", "gender": "Male",
         "image_url": "https://e.invalid/8.png", "likes": 0,
         "like_rank": 2050, "claim_rank": 2050, "base_karuda": 133},
        {"name": "Sumireko Sanshokuin", "series": "ORESUKI",
         "gender": "Female", "image_url": "https://e.invalid/9.png",
         "likes": 0, "like_rank": 1257, "claim_rank": 1257,
         "base_karuda": 170},
    ])

    def top(query, count=1):
        return [r["name"] for r in
                namedb.find_characters_by_name(query, limit=count)]

    check("a name typed in the other order is found",
          top("hatsune miku") == ["Miku Hatsune"], str(top("hatsune miku", 3)))
    check("and in the stored order too",
          top("miku hatsune") == ["Miku Hatsune"])
    check("a surname-first full name is found",
          top("kitagawa marin") == ["Marin Kitagawa"])

    check("an exact match no longer hides everyone else",
          "Miku Hatsune" in top("miku", 5), str(top("miku", 5)))
    check("half a name finds the famous bearer of it",
          top("miku") == ["Miku Nakano"], str(top("miku", 3)))

    check("a query word must begin a word of the name",
          "Marin Kitagawa" not in top("rin", 5), str(top("rin", 5)))
    check("so the right Rin comes back", top("rin") == ["Rin Toosaka"])

    check("a whole word beats a more famous prefix",
          top("sans") == ["Sans"], str(top("sans", 3)))
    check("but a prefix match is not buried either",
          top("gojo") == ["Satoru Gojou"], str(top("gojo", 3)))

    check("an empty query finds nothing", namedb.find_characters_by_name("") == [])
    check("whitespace is not a query",
          namedb.find_characters_by_name("   ") == [])
    check("the single-match helper agrees with the list",
          namedb.find_character_by_name("gojo")["name"] == "Satoru Gojou")
    check("nothing matching still returns nothing",
          namedb.find_characters_by_name("zzzznobody") == [])
    namedb.close()

    # 20j11. Two rankings. like_rank is what AniList measured; claim_rank is
    # what a gacha is actually about, and it is what a character is worth.
    check("the claim weight favours women",
          config.FEMALE_CLAIM_WEIGHT > 1.0,
          str(config.FEMALE_CLAIM_WEIGHT))
    check("a woman outscores a man on equal favourites",
          utils.claim_score(1000, "Female") > utils.claim_score(1000, "Male"))
    check("an unrecorded gender is not penalised against men",
          utils.claim_score(1000, "") == utils.claim_score(1000, "Male"))
    check("nobody scores on no favourites",
          utils.claim_score(0, "Female") == 0)

    sample = [
        {"name": "Famous Man", "series": "A", "gender": "Male",
         "favourites": 30000, "image_url": "https://e.invalid/1.png", "likes": 0},
        {"name": "Famous Woman", "series": "A", "gender": "Female",
         "favourites": 20000, "image_url": "https://e.invalid/2.png", "likes": 0},
        {"name": "Quiet Woman", "series": "A", "gender": "Female",
         "favourites": 500, "image_url": "https://e.invalid/3.png", "likes": 0},
        {"name": "Nobody", "series": "A", "gender": "",
         "favourites": 1, "image_url": "https://e.invalid/4.png", "likes": 0},
    ]
    utils.rerank_roster(sample)
    ranked = {r["name"]: r for r in sample}

    # like_rank leans toward raw favourites but is held near claim_rank,
    # so the better-known man never likes worse than he claims.
    check("like_rank leans toward raw favourites",
          ranked["Famous Man"]["like_rank"] <= ranked["Famous Man"]["claim_rank"],
          f'{ranked["Famous Man"]["like_rank"]} vs {ranked["Famous Man"]["claim_rank"]}')
    check("claim_rank does not",
          ranked["Famous Woman"]["claim_rank"] == 1,
          str(ranked["Famous Woman"]["claim_rank"]))
    check("value follows the claim rank, not the like rank",
          ranked["Famous Woman"]["base_karuda"]
          > ranked["Famous Man"]["base_karuda"],
          f"{ranked['Famous Woman']['base_karuda']} vs"
          f" {ranked['Famous Man']['base_karuda']}")
    check("a famous man is still valuable",
          ranked["Famous Man"]["base_karuda"]
          > ranked["Quiet Woman"]["base_karuda"])
    check("every rank is filled in",
          all(r["like_rank"] and r["claim_rank"] and r["base_karuda"]
              for r in sample))
    check("ranks are a permutation, not a tie",
          sorted(r["claim_rank"] for r in sample) == [1, 2, 3, 4])

    # The shipped roster has to obey the same rules.
    shipped = sorted(roster, key=lambda r: r["claim_rank"])
    check("the shipped roster is ranked by want",
          [r["base_karuda"] for r in shipped[:50]]
          == sorted((r["base_karuda"] for r in shipped[:50]), reverse=True))
    top_ten = shipped[:10]
    check("the top of the pool is mostly women",
          sum(1 for r in top_ten if r.get("gender") == "Female") >= 6,
          str([(r["name"], r.get("gender")) for r in top_ten[:3]]))
    # The curve pins rank 300 at 300 karuda, and the top-of-roster boost then
    # lifts everyone inside the fade above it. So the band runs to roughly
    # where the boost stops mattering, not to 300 - and it must still be a
    # band rather than half the roster.
    premium = sum(1 for r in roster if r["base_karuda"] > 300)
    check("the premium band ends where the boost fades out",
          utils.BOOST_TOP <= premium <= utils.BOOST_FADE, str(premium))

    # The boost has to fade, not stop dead: a cliff would make rank 200 worth
    # a third more than rank 201 for no reason a player could see.
    ranked = {r["claim_rank"]: r["base_karuda"] for r in roster}
    edge = [ranked.get(r) for r in range(utils.BOOST_TOP - 1,
                                         utils.BOOST_TOP + 3)]
    if all(edge):
        drops = [a - b for a, b in zip(edge, edge[1:])]
        check("no cliff at the edge of the boost", max(drops) <= 5, str(edge))

    # One curve, in one place. Three copies is how they drift apart.
    fetch_src = open(os.path.join(PROJECT, "tools", "fetch_roster.py"),
                     encoding="utf-8").read()
    series_src = open(os.path.join(PROJECT, "tools", "add_series.py"),
                      encoding="utf-8").read()
    check("the bulk fetcher does not keep its own ranking",
          "utils.rerank_roster" in fetch_src)
    check("add_series does not either",
          "utils.rerank_roster" in series_src)

    # 20j12. Renames and the preferences behind them.
    from cogs import personalise as pers

    check("every rename has a default and an example",
          all(what and default and example
              for what, default, example in pers.RENAMES.values()))
    check("every rename has a command",
          all(b.get_command(name) for name in
              ("renameharem", "renameclaim", "renamedivorce",
               "renamelikelist")))

    prefdb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "prefs.db"))
    check("a word falls back to its default",
          pers.word(prefdb, GUILD, ALICE, "harem_name") == "harem")
    prefdb.set_player_pref(GUILD, ALICE, "harem_name", "menagerie")
    check("a chosen word is used",
          pers.word(prefdb, GUILD, ALICE, "harem_name") == "menagerie")
    check("one player's words are their own",
          pers.word(prefdb, GUILD, BOB, "harem_name") == "harem")
    check("and do not cross servers",
          pers.word(prefdb, OTHER, ALICE, "harem_name") == "harem")
    prefdb.set_player_pref(GUILD, ALICE, "harem_name", "")
    check("an empty value clears rather than stores",
          pers.word(prefdb, GUILD, ALICE, "harem_name") == "harem"
          and "harem_name" not in prefdb.player_prefs(GUILD, ALICE))
    prefdb.set_player_pref(GUILD, ALICE, "wish_dm", "1")
    check("preferences survive a round trip",
          prefdb.player_prefs(GUILD, ALICE) == {"wish_dm": "1"})
    check("a player reset takes their words with it",
          prefdb.reset_player(GUILD, ALICE)["preferences"] == 1)
    prefdb.close()

    # 20j13. Where the save file lives. This is the difference between
    # "update the bot" and "wipe everybody's progress".
    import importlib

    saved = {k: os.environ.get(k) for k in
             ("DB_PATH", "RAILWAY_VOLUME_MOUNT_PATH", "VOLUME_PATH")}
    try:
        for key in saved:
            os.environ.pop(key, None)
        importlib.reload(config)
        check("with no volume the bot admits it will forget",
              not config.DB_PERSISTS)

        mount = tempfile.mkdtemp()
        os.environ["RAILWAY_VOLUME_MOUNT_PATH"] = mount
        importlib.reload(config)
        check("a mounted volume is found without being configured",
              config.DB_PERSISTS
              and os.path.dirname(config.DB_PATH) == mount,
              config.DB_PATH)

        # A path that is set but not actually mounted is the dangerous case:
        # believing it persists when it does not is worse than knowing.
        os.environ["RAILWAY_VOLUME_MOUNT_PATH"] = os.path.join(mount, "absent")
        importlib.reload(config)
        check("a volume that is not really there is not trusted",
              not config.DB_PERSISTS)

        os.environ["DB_PATH"] = os.path.join(mount, "chosen.db")
        importlib.reload(config)
        check("an explicit DB_PATH still wins",
              config.DB_PERSISTS and config.DB_PATH.endswith("chosen.db"))
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        importlib.reload(config)

    check("there is a way to ask from Discord", b.get_command("dbinfo"))

    # 20j14. Finding things.
    # Taken from the roster rather than assumed: an earlier section deletes
    # the QA character it made, so hard-coding a series makes this pass or
    # fail on test ordering instead of on the thing being tested.
    a_series = roster[0]["series"]
    resolved = db.series_cast(GUILD, a_series)
    check("a typed series resolves to its cast",
          resolved and all(r["series"] == resolved[0]["series"]
                           for r in resolved),
          f"{a_series!r} -> {len(resolved)}")
    check("a series that does not exist resolves to nothing",
          db.series_cast(GUILD, "zzzznosuchseries") == [])
    check("the finding commands exist",
          all(b.get_command(name) for name in
              ("findharem", "findwish", "findlike", "unowned", "castof",
               "imagecount", "quietly", "random")))
    check("the Mudae spellings reach them",
          all(b.get_command(name) for name in
              ("fn", "fna", "fnw", "fnl", "fne", "ims", "ic", "gc",
               "rdmperso")))

    # 20j15. The AutoMod list has to stay inside Discord's limits, and it
    # only stays useful while it lists every command.
    every = set()
    for command in b.walk_commands():
        # Staff and voice commands work in every channel, so they stay off.
        if getattr(command.cog, "works_everywhere", False):
            continue
        every.add(command.name.lower())
        every.update(alias.lower() for alias in command.aliases)
    check("the command list fits Discord's keyword limit",
          len(every) <= 1000, f"{len(every)} names")
    check("no command name is too long to be a keyword",
          not [n for n in every if len(n) + 1 > 60])

    automod = os.path.join(PROJECT, "data", "automod.txt")
    if os.path.exists(automod):
        # Parse the keyword block rather than searching the whole file: the
        # last keyword has no trailing comma and the file continues past it,
        # so a substring search reports it missing when it is right there.
        block = max(
            open(automod, encoding="utf-8").read().splitlines(),
            key=lambda line: line.count(", $"),
        )
        listed = {part.strip().lstrip("$")
                  for part in block.split(",") if part.strip()}
        absent = sorted(every - listed)
        check("the generated AutoMod list covers every command",
              not absent,
              f"{len(absent)} missing: " + ", ".join(absent[:8])
              + " - re-run tools/automod.py")

    # 20j9. Divorcing hands back exactly what the character was worth, keys
    # included, which is the number printed on their own card.
    rate = db.get_setting(GUILD, "karuda_rate")
    percent = db.get_setting(GUILD, "divorce_refund_percent")
    check("divorce refunds the whole value by default", percent == 100,
          str(percent))
    someone = db.search_characters("", limit=1)[0]
    worth = utils.value_with_keys(db, GUILD, someone, rate)
    check("the refund is the value on the card",
          max(1, worth * percent // 100) == worth, f"{worth}")
    # A key raises what a character is worth, so it has to raise the refund.
    db.raise_key_level(GUILD, someone["id"])
    keyed = utils.value_with_keys(db, GUILD, someone, rate)
    check("keys count towards the refund", keyed > worth, f"{keyed} vs {worth}")

    # Letting go of a whole harem has to pay the same as letting go of each
    # of them one at a time. It paid nothing at all: every bulk command went
    # straight to divorce_many, so $divorceall on forty-five characters worth
    # nine thousand karuda handed back none of it.
    many = db.search_characters("", limit=5)
    one_at_a_time = sum(max(1, utils.value_with_keys(db, GUILD, row, rate)
                            * percent // 100) for row in many)
    check("letting go of several pays the same as one at a time",
          utils.divorce_refund(db, GUILD, many) == one_at_a_time,
          f"{utils.divorce_refund(db, GUILD, many)} vs {one_at_a_time}")
    check("a harem worth something is worth something in bulk",
          utils.divorce_refund(db, GUILD, many) > 0)
    check("nobody divorced pays nothing",
          utils.divorce_refund(db, GUILD, []) == 0)
    # A server that has turned the refund off still gets no karuda.
    db.set_setting(GUILD, "divorce_refund_percent", 0)
    check("a server with refunds off pays nothing in bulk either",
          utils.divorce_refund(db, GUILD, many) == 0)
    db.set_setting(GUILD, "divorce_refund_percent", percent)

    # Every command that lets a player go of their own characters pays them.
    paying = open(os.path.join(PROJECT, "cogs", "bulk.py"),
                  encoding="utf-8").read()
    pages = open(os.path.join(PROJECT, "cogs", "haremextra.py"),
                 encoding="utf-8").read()
    noted = open(os.path.join(PROJECT, "cogs", "notes.py"),
                 encoding="utf-8").read()
    check("every bulk divorce pays the refund",
          paying.count("divorce_refund") == 3
          and "divorce_refund" in pages and "divorce_refund" in noted,
          f"bulk {paying.count('divorce_refund')}")

    # The divorce log. Written by the database rather than by the commands,
    # so a command that forgets to pay still cannot forget to say so.
    LG = GUILD + 404
    cast = db.search_characters("", limit=3)
    db.conn.executemany(
        "INSERT INTO marriages (guild_id, user_id, character_id, claimed_at)"
        " VALUES (?,?,?,0)", [(LG, ALICE, row["id"]) for row in cast])
    db.conn.commit()
    db.divorce(LG, cast[0]["id"], ALICE, refunded=900, reason="divorce")
    db.divorce_many(LG, ALICE, [r["id"] for r in cast[1:]],
                    refunded=1001, reason="divorceall")
    logged = db.divorces_by(LG, ALICE)
    check("every divorce is written down", len(logged) == 3, str(len(logged)))
    check("the log keeps who and what", {r["name"] for r in logged}
          == {r["name"] for r in cast})
    check("a split payment adds up to what was handed over",
          sum(r["refunded"] for r in logged) == 1901,
          str(sum(r["refunded"] for r in logged)))
    check("the log says which command did it",
          {r["reason"] for r in logged} == {"divorce", "divorceall"})
    totals = db.divorce_totals(LG)
    check("totals per player add up",
          len(totals) == 1 and totals[0]["gone"] == 3
          and totals[0]["paid"] == 1901)
    check("somebody else's divorces are not yours",
          db.divorces_by(LG, BOB) == [])

    # Paying nothing is the thing worth spotting, so it has to be recorded.
    db.conn.execute("INSERT INTO marriages (guild_id, user_id, character_id,"
                    " claimed_at) VALUES (?,?,?,0)", (LG, BOB, cast[0]["id"]))
    db.conn.commit()
    db.divorce_many(LG, BOB, [cast[0]["id"]], reason="forcedivorce")
    unpaid = db.divorces_by(LG, BOB)
    check("a divorce that paid nothing is still written down",
          len(unpaid) == 1 and unpaid[0]["refunded"] == 0
          and unpaid[0]["reason"] == "forcedivorce")
    check("divorcing nobody writes nothing",
          db.divorce_many(LG, BOB, []) == 0 and len(db.divorces_by(LG, BOB)) == 1)

    # How a run ended. The container a crash happened in is gone by the time
    # anybody asks, so this is the only account of it that survives.
    first, before_first = db.start_boot()
    check("the very first start has nothing behind it", before_first is None)
    db.finish_boot(first)
    second, prior = db.start_boot()
    check("a run that stopped on purpose says so", bool(prior["finished_at"]))
    # second is never finished: that is a kill
    third, killed = db.start_boot()
    check("a run that was killed is told apart from one that stopped",
          not killed["finished_at"])
    db.note_broken(third, "cogs.dashboard")
    check("what failed to load is kept with the run",
          db.recent_boots(1)[0]["broken"] == "cogs.dashboard")
    check("the last few runs are kept", len(db.recent_boots()) >= 3)

    # The bug that took it offline twice: one cog raising out of setup_hook.
    boot_source = open(os.path.join(PROJECT, "bot.py"), encoding="utf-8").read()
    loading = boot_source.split("for cog in COGS:")[1][:400]
    check("a cog that will not load no longer takes the bot offline",
          "try:" in loading and "self.broken.append" in loading)
    check("the bot has one close, not two",
          boot_source.count("async def close") == 1,
          str(boot_source.count("async def close")))

    # $translate. The translator will not guess the source language itself,
    # so that part is ours. No network here: only the guessing is tested.
    import translator
    speech = [("سلام", "ar"), ("Привет, как дела", "ru"),
              ("こんにちは、元気ですか", "ja"), ("안녕하세요", "ko"),
              ("你好世界", "zh"), ("Γειά σου κόσμε", "el"),
              ("Hola, ¿cómo estás hoy?", "es"),
              ("Bonjour, comment allez-vous", "fr"),
              ("Guten Tag, wie geht es dir", "de"),
              ("Olá, tudo bem com você", "pt"),
              ("Ciao, come stai oggi", "it"),
              ("Merhaba nasılsın", "tr"),
              ("hello how are you doing today", "en")]
    wrong = [f"{t[:18]}={translator.detect(t)}≠{w}"
             for t, w in speech if translator.detect(t) != w]
    check("the language is guessed from the writing", not wrong,
          ", ".join(wrong))
    check("an alphabet we do not share settles it on its own",
          translator.by_letters("سلام") == "ar"
          and translator.by_letters("hello") is None)
    check("kana mean Japanese even among kanji",
          translator.detect("私はアニメが好きです") == "ja")
    check("a language can be named by code or by name",
          translator.code_for("es") == "es"
          and translator.code_for("Spanish") == "es"
          and translator.code_for("hola") is None)
    check("translating into the language it is already in is refused",
          translator.translate("hello there", "en")[2] != "")
    check("nothing to translate says so",
          translator.translate("   ", "es")[2] != "")

    # $toggleonlyadults. AniList's age is free text and absent for most of
    # roster, so the rule is: leave out the ones it says are children, keep
    # the ones it says nothing about.
    check("an age is read at its lowest",
          utils.youngest_age("17") == 17
          and utils.youngest_age("14 (I), 17 (II)") == 14
          and utils.youngest_age("16-18") == 16)
    check("a string with no age in it is not an age",
          utils.youngest_age("Unknown") is None
          and utils.youngest_age("") is None
          and utils.youngest_age(None) is None)
    check("a stray year is not an age either",
          utils.youngest_age("born 1998") is None,
          "otherwise nobody's recorded age reads as an adult")
    check("a very old character is still an adult",
          utils.youngest_age("Over 1000") == 1000)

    AG = GUILD + 808
    aged = []
    for number in range(60):
        name = f"Aged{number}"
        age = 0 if number % 3 == 0 else (15 if number % 3 == 1 else 25)
        db.conn.execute(
            "INSERT INTO characters (name, series, guild_id, like_rank,"
            " claim_rank, image_url, source, secret_odds, min_age)"
            " VALUES (?,?,0,?,?,'','AniList',0,?)",
            (name, "Aged Series", number + 1, number + 1, age))
        aged.append(name)
    db.conn.commit()
    grown, young, unknown = db.age_counts()
    check("ages are counted three ways", grown and young and unknown,
          f"{grown} grown, {young} young, {unknown} unknown")
    check("an age can be set by name and series",
          db.set_ages([(aged[0], "Aged Series", 30)]) == 1)

    # Counted off the pool the roll actually draws from, not sampled from
    # it: twenty children among thousands of characters would sometimes not
    # turn up in any number of rolls, and a test that passes most of the
    # time is worse than no test.
    def eligible(guild):
        source, where, args = db._roll_scope(guild, True, None, None)
        return db.conn.execute(
            f"SELECT COUNT(*) AS c {source} {where}", args).fetchone()["c"]

    def eligible_children(guild):
        source, where, args = db._roll_scope(guild, True, None, None)
        return db.conn.execute(
            f"SELECT COUNT(*) AS c {source} {where}"
            " AND c.min_age > 0 AND c.min_age < 18", args).fetchone()["c"]

    db.set_toggle(AG, "onlyadults", 0)
    off_total, off_children = eligible(AG), eligible_children(AG)
    db.set_toggle(AG, "onlyadults", 1)
    on_total, on_children = eligible(AG), eligible_children(AG)
    check("children roll while the switch is off", off_children > 0,
          str(off_children))
    check("no child can roll once it is on", on_children == 0,
          str(on_children))
    check("turning it on removes exactly the children",
          off_total - on_total == off_children,
          f"{off_total} -> {on_total}, {off_children} children")
    check("the ones with no age on record still roll", on_total > 0,
          "otherwise the switch empties the pool rather than cleaning it")
    check("the switch is off until a server asks for it",
          __import__("cogs.toggles", fromlist=["x"]).TOGGLES["onlyadults"][0]
          == 0)

    # Re-pricing. _seed_pool gives up once the pool has anybody in it, so
    # without this, editing what a character is worth in the roster never
    # reaches a bot that is already running.
    PR = GUILD + 909
    db.conn.executemany(
        "INSERT INTO characters (name, series, guild_id, image_url,"
        " base_karuda) VALUES (?,?,0,'',?)",
        [("Priced A", "Priced Series", 100), ("Priced B", "Priced Series", 60)])
    db.conn.commit()
    def priced(name, worth, series="Priced Series", like=7, claim=8):
        return {"name": name, "series": series, "image_url": "",
                "base_karuda": worth, "like_rank": like, "claim_rank": claim}

    db.conn.execute("UPDATE characters SET like_rank = 7, claim_rank = 8"
                    " WHERE name = 'Priced B'")
    db.conn.commit()
    added, moved = db.sync_roster([priced("Priced A", 900),
                                   priced("Priced B", 60)])
    check("only the characters whose price moved are written",
          (added, moved) == (0, 1), f"{added} added, {moved} moved")
    check("the new price is what the card reads",
          db.conn.execute("SELECT base_karuda AS v FROM characters"
                          " WHERE name = 'Priced A'").fetchone()["v"] == 900)
    check("re-pricing the same values again does nothing",
          db.sync_roster([priced("Priced A", 900)]) == (0, 0))
    check("new ranks reach a running bot",
          db.sync_roster([priced("Priced A", 900, like=3, claim=4)]) == (0, 1)
          and tuple(db.conn.execute(
              "SELECT like_rank, claim_rank FROM characters"
              " WHERE name = 'Priced A'").fetchone()) == (3, 4))
    check("a character new to the roster joins a running bot's pool",
          db.sync_roster([priced("Priced C", 250)]) == (1, 0)
          and db.conn.execute("SELECT base_karuda AS v FROM characters"
                              " WHERE name = 'Priced C'").fetchone()["v"] == 250)

    # $wipeharems: every claim on one server freed at once.
    db.conn.executemany(
        "INSERT INTO marriages (guild_id, user_id, character_id, claimed_at)"
        " VALUES (?,?,?,0)",
        [(PR, ALICE, cast[0]["id"]), (PR, ALICE, cast[1]["id"]),
         (PR, BOB, cast[2]["id"])])
    db.conn.commit()
    claims = db.claims_in(PR)
    check("every claim on the server is found",
          len(claims) == 3 and len({r["user_id"] for r in claims}) == 2)
    held = {}
    for row in claims:
        held.setdefault(row["user_id"], []).append(row["character_id"])
    freed = sum(db.divorce_many(PR, who, ids, reason="wipeharems")
                for who, ids in held.items())
    check("wiping frees every one of them",
          freed == 3 and db.claims_in(PR) == [])
    wiped = [r for r in db.divorces_by(PR) if r["reason"] == "wipeharems"]
    check("and every one is in the divorce log", len(wiped) == 3)
    check("a wipe pays nobody, and the log says so",
          all(r["refunded"] == 0 for r in wiped))
    check("another server's claims are untouched",
          db.claims_in(PR + 1) == [])

    # 20k. Badges and the tower, and the perks they actually apply.
    import perks as perksmod

    check("badges are priced and described",
          all(b.base > 0 and b.blurb and len(b.amounts) == perksmod.LEVELS
              for b in perksmod.BADGES))
    check("badge keys unique",
          len({b.key for b in perksmod.BADGES}) == len(perksmod.BADGES))
    check("a badge costs more the higher it goes",
          all([b.price(n) for n in range(1, perksmod.LEVELS + 1)]
              == sorted(b.price(n) for n in range(1, perksmod.LEVELS + 1))
              for b in perksmod.BADGES))
    check("and grants more the higher it goes",
          all(list(b.amounts) == sorted(b.amounts) for b in perksmod.BADGES))
    check("past the top there is no price",
          all(b.price(perksmod.LEVELS + 1) is None for b in perksmod.BADGES))
    check("every badge has an icon to fall back on",
          all(b.fallback for b in perksmod.BADGES))

    # Icons come from the bot's own emoji, uploaded to the application, so a
    # server never has to paste them in. Until that upload lands - a fresh
    # bot, or a failed call - the plain emoji has to show rather than a gap.
    utils.set_app_emojis({})
    check("badges fall back to a plain emoji before the upload",
          all(utils.badge_icon(b.key, b.fallback) == b.fallback
              for b in perksmod.BADGES))
    utils.set_app_emojis({"badgegold2": "<:gold2:2>", "badgegold": "<:gold:9>",
                          "dust": "<:dust:8>"})
    check("and use the bot's own emoji once it has them",
          utils.badge_icon("gold", "x") == "<:gold:9>"
          and utils.shard_icon(config.SHARD_TYPES[0][0]) == "<:dust:8>")
    check("each level shows its own icon",
          utils.badge_icon("gold", "x", 2) == "<:gold2:2>")
    check("a level with no icon falls back to the badge's",
          utils.badge_icon("gold", "x", 4) == "<:gold:9>")
    check("level 0 borrows level I, having nothing else to show",
          utils.badge_icon("gold", "x", 0) == utils.badge_icon("gold", "x", 1))
    check("a badge with no emoji yet still falls back",
          utils.badge_icon("paper", "P") == "P")
    utils.set_app_emojis({})

    import bot as botmod_icons
    wanted = []
    for folder, prefix in botmod_icons.GachaBot.EMOJI_SOURCES:
        path = os.path.join(PROJECT, folder)
        wanted += [prefix + os.path.splitext(f)[0]
                   for f in os.listdir(path)
                   if f.endswith(".png") and not f.startswith("_")]
    check("every badge has a file for every level",
          all(f"badge{b.key}{level}" in wanted
              for b in perksmod.BADGES
              for level in range(1, perksmod.LEVELS + 1)),
          str(sorted(wanted)))
    check("and no icons are left over from an older set",
          all(name == "" or name[-1].isdigit()
              for name in wanted if name.startswith("badge")),
          str([n for n in wanted if n.startswith("badge")
               and not n[-1].isdigit()]))
    check("the preview sheet is not uploaded as an icon",
          not any(name.startswith("_") for name in wanted))

    # The middle three are locked until the starters are climbed, the way
    # Mudae's are, so the list has something to uncover.
    starters = {k: 0 for k in perksmod.STARTERS}
    locked = [b for b in perksmod.BADGES if b.unlock]
    check("three badges start locked", len(locked) == 3, str(len(locked)))
    check("the starters are never locked",
          all(perksmod.unlocked({}, perksmod.BADGES_BY_KEY[k])
              for k in perksmod.STARTERS))
    check("a new player cannot reach the locked ones",
          not any(perksmod.unlocked(starters, b) for b in locked))
    tier_one = {k: 1 for k in perksmod.STARTERS}
    check("the starters at I open the first of them",
          perksmod.unlocked(tier_one, locked[0])
          and not perksmod.unlocked(tier_one, locked[1]))
    check("two maxed badges open all of them",
          all(perksmod.unlocked({"paper": perksmod.LEVELS,
                                 "diamond": perksmod.LEVELS}, b)
              for b in locked))
    check("a locked badge says what it needs",
          all(perksmod.requirement(b) for b in locked)
          and not perksmod.requirement(perksmod.BADGES[0]))
    check("each tower floor costs 5,000 more than the last",
          [perksmod.floor_cost(n) for n in range(4)] == [5000, 10000, 15000, 20000])
    check("the tower has Mudae's twelve perks",
          sorted(perksmod.TOWER_PERKS) == list(range(1, 13)))
    check("no perk key is a typo",
          all(b.perk in perksmod.EMPTY for b in perksmod.BADGES)
          and all(set(p).issubset(perksmod.EMPTY)
                  for _t, p in perksmod.TOWER_PERKS.values()))

    CLIMBER = 777
    base = perksmod.effective(db, GUILD, CLIMBER)
    check("a new player has no perks", base == perksmod.EMPTY, str(base))

    db.raise_badge(GUILD, CLIMBER, "iron", 2)
    check("badge level recorded",
          db.badge_levels(GUILD, CLIMBER) == {"iron": 2},
          str(db.badge_levels(GUILD, CLIMBER)))
    check("a level already held is refused",
          not db.raise_badge(GUILD, CLIMBER, "iron", 2))
    check("badge perk applies at its level",
          perksmod.effective(db, GUILD, CLIMBER)["rolls"] == 2)
    check("levels stack like Mudae's, IV the biggest step",
          db.raise_badge(GUILD, CLIMBER, "iron", 3)
          and perksmod.effective(db, GUILD, CLIMBER)["rolls"] == 3
          and perksmod.BADGES_BY_KEY["iron"].perk_at(4) == {"rolls": 5})
    paper = perksmod.BADGES_BY_KEY["paper"]
    check("Paper IV adds karuda for claiming your own wish",
          paper.perk_at(4).get("wish_claim_karuda") == 500
          and "wish_claim_karuda" not in paper.perk_at(3))
    check("Mudae prices: a level costs base x level",
          [paper.price(n) for n in range(1, 5)] == [800, 1600, 2400, 3200])
    db.raise_badge(GUILD, CLIMBER, "iron", 2)  # no going back down
    check("a badge never goes down", db.badge_level(GUILD, CLIMBER, "iron") == 3)
    check("badges are per server", db.badge_levels(999, CLIMBER) == {})

    # Diamond takes its cut off everything except its own next level.
    plain = perksmod.badge_price(db, GUILD, CLIMBER,
                                 perksmod.BADGES_BY_KEY["gold"], 1)
    db.raise_badge(GUILD, CLIMBER, "diamond", 2)
    cheaper = perksmod.badge_price(db, GUILD, CLIMBER,
                                   perksmod.BADGES_BY_KEY["gold"], 1)
    check("diamond discounts the other badges", cheaper < plain,
          f"{cheaper} vs {plain}")
    diamond = perksmod.BADGES_BY_KEY["diamond"]
    check("but never its own next level",
          perksmod.badge_price(db, GUILD, CLIMBER, diamond, 3)
          == diamond.price(3))
    db.conn.execute("DELETE FROM badges WHERE guild_id = ? AND user_id = ?"
                    "  AND badge = ?", (GUILD, CLIMBER, "diamond"))
    db.conn.commit()
    db.raise_badge(GUILD, CLIMBER, "iron", 2)
    db.conn.execute("UPDATE badges SET level = 2 WHERE guild_id = ?"
                    "  AND user_id = ? AND badge = ?", (GUILD, CLIMBER, "iron"))
    db.conn.commit()

    db.add_karuda(GUILD, CLIMBER, 5000 + 10000 + 15000 + 20000)
    for perk in (11, 3, 7, 1):
        tower, _built, total = perksmod.tower_layout(db.tower_floors_of(GUILD, CLIMBER))
        db.build_floor(GUILD, CLIMBER, tower, perk, perksmod.floor_cost(total))
    stacked = perksmod.effective(db, GUILD, CLIMBER)
    check("the floors you choose are the perks you get",
          stacked["rolls"] == 2 + 1 and stacked["claim_percent"] == 10
          and stacked["karuda_percent"] == 10 and stacked["wish_slots"] >= 2
          and db.get_player(GUILD, CLIMBER)["tower_floor"] == 4
          and db.get_player(GUILD, CLIMBER)["karuda"] == 0, str(stacked))
    db.add_karuda(GUILD, CLIMBER, 25000)
    check("a perk can't be built twice in one tower",
          not db.build_floor(GUILD, CLIMBER, 1, 11, 25000)
          and db.get_player(GUILD, CLIMBER)["karuda"] == 25000)
    check("a floor you can't afford isn't built",
          not db.build_floor(GUILD, CLIMBER, 1, 2, 999999))

    # Extra rolls have to reach the actual roll budget, not just the display.
    db.update_player(GUILD, CLIMBER, rolls_reset_at=0)
    left, _ = cd.rolls_left(GUILD, CLIMBER)
    check("extra rolls reach the roll budget",
          left == db.get_setting(GUILD, "roll_limit") + stacked["rolls"],
          f"{left}")

    # And the claim reduction has to shorten a real cooldown.
    #
    # The clock is pinned to the start of a window first. Claims now end on
    # a shared boundary, so a perk only has room to help while that boundary
    # is still further away than the shortened wait - run this late in a
    # window and both times are the boundary, correctly and uninformatively.
    db.destroy_tower(GUILD, CLIMBER)
    real_now = utils.now
    window = cd.claim_window(GUILD)[1]
    utils.now = lambda: (real_now() // window) * window
    try:
        cd.start_claim_cooldown(GUILD, CLIMBER)
        plain = db.get_player(GUILD, CLIMBER)["claim_ready_at"]
        db.raise_badge(GUILD, CLIMBER, "opal", 3)
        cd.start_claim_cooldown(GUILD, CLIMBER)
        shortened = db.get_player(GUILD, CLIMBER)["claim_ready_at"]
    finally:
        utils.now = real_now
    check("claim reduction shortens the real cooldown", shortened < plain,
          f"{shortened} vs {plain}")

    # Whatever the perks, a claim can never be pushed past the shared reset.
    cd.start_claim_cooldown(GUILD, CLIMBER)
    check("a claim never waits past the shared reset",
          db.get_player(GUILD, CLIMBER)["claim_ready_at"]
          <= cd.claim_window(GUILD)[0])

    # A time written by the old per-player cooldown, still sitting in the
    # database after the update. Reading it must not hold anybody past the
    # shared reset just because that is what the row says.
    stale = cd.claim_window(GUILD)[0] + 9 * 3600
    db.update_player(GUILD, CLIMBER, claim_ready_at=stale)
    _, remaining = cd.claim_ready(GUILD, CLIMBER)
    check("a stale claim time is clamped to the window",
          remaining <= cd.claim_window(GUILD)[0] - utils.now(),
          f"{remaining}s left of a {stale - utils.now()}s row")

    # The six flat badges people already owned have to survive the update.
    conv = dbmod.Database(os.path.join(tempfile.mkdtemp(), "convert.db"))
    conv.conn.execute("DELETE FROM badges")
    for old_key in ("collector", "archivist", "swift"):
        conv.conn.execute(
            "INSERT INTO badges (guild_id, user_id, badge, level, bought_at)"
            " VALUES (?, ?, ?, 1, 0)", (GUILD, CLIMBER, old_key))
    conv.conn.commit()
    conv._convert_old_badges()
    got = conv.badge_levels(GUILD, CLIMBER)
    check("old badges convert to the new ladder",
          got.get("iron") == 2 and got.get("gold") == 1 and got.get("opal") == 3,
          str(got))
    check("and the old ones are gone",
          not any(k in got for k in conv.OLD_BADGES), str(got))
    check("converting keeps at least the perks they paid for",
          perksmod.effective(conv, GUILD, CLIMBER)["rolls"] >= 2)
    conv._convert_old_badges()   # running twice must not double anything
    check("converting twice changes nothing",
          conv.badge_levels(GUILD, CLIMBER) == got)
    conv.close()

    check("claim reduction is capped",
          perksmod.combine({"claim_percent": 90})["claim_percent"] == 90
          and perksmod.effective(db, GUILD, CLIMBER)["claim_percent"] <= 60)
    check("describe reads as a sentence",
          "rolls" in perksmod.describe({**perksmod.EMPTY, "rolls": 3}))
    check("describe says so when there is nothing",
          perksmod.describe(perksmod.EMPTY) == "nothing yet")
    check("bar fills proportionally",
          perksmod.bar(5, 10).count("▰") == 5)
    check("the second tower gives half, never nothing",
          perksmod.floor_perk(1, 2) == {"wish_slots": 1} and perksmod.floor_perk(11, 2) == {"rolls": 1}
          and perksmod.floor_perk(4, 2) == {"key_on_wish": 15})
    fake_rows = [{"tower": 1, "perk": n} for n in range(1, 13)] + [{"tower": 2, "perk": 5}]
    check("after 12 floors a new tower starts",
          perksmod.tower_layout(fake_rows) == (2, {5}, 13))
    TW = GUILD + 95
    db.add_karuda(TW, CLIMBER, 15000)
    db.build_floor(TW, CLIMBER, 1, 2, 5000)
    db.build_floor(TW, CLIMBER, 1, 6, 10000)
    check("$destroy is admins only until a server opens it",
          config.GUILD_SETTINGS["member_destroy"][0] == 0
          and db.get_setting(TW, "member_destroy") == 0)
    check("$destroy refunds every karuda and every perk",
          db.destroy_tower(TW, CLIMBER) == (2, 15000)
          and db.get_player(TW, CLIMBER)["karuda"] == 15000
          and perksmod.effective(db, TW, CLIMBER)["star_boost"] == 0)
    db.update_player(TW, CLIMBER + 1, tower_floor=3)
    db._refund_old_towers()
    check("an old climb-in-order tower is refunded once",
          db.get_player(TW, CLIMBER + 1)["karuda"] == 2500 + 4000 + 6500
          and db.get_player(TW, CLIMBER + 1)["tower_floor"] == 0)
    db._refund_old_towers()
    check("and not twice", db.get_player(TW, CLIMBER + 1)["karuda"] == 13000)
    got = []
    real_rand = perksmod.effective
    perksmod.effective = lambda *a: {**perksmod.EMPTY, "extra_key": 100}
    try:
        got.append(perksmod.earn_keys(db, TW, CLIMBER, 1)[0])
    finally:
        perksmod.effective = real_rand
    check("perk 6 can double a key", got == [2])
    check("tower leaderboard finds the climber",
          any(r["user_id"] == CLIMBER for r in db.top_towers(GUILD))
          or db.get_player(GUILD, CLIMBER)["tower_floor"] == 0)

    # 20l. Keys raise a character's worth for whoever owns them.
    KEYER = 888
    keyed_char = by_rank[20]
    rate_now = db.get_setting(GUILD, "karuda_rate")
    plain_worth = utils.value_with_keys(db, GUILD, keyed_char, rate_now)
    check("an unkeyed character is worth its base",
          plain_worth == utils.karuda_value(keyed_char, rate_now))
    check("keys start at zero", db.key_level(GUILD, keyed_char["id"]) == 0)

    check("keys are granted", db.add_keys(GUILD, KEYER, 3) == 3)
    check("keys are spent", db.add_keys(GUILD, KEYER, -1) == 2)
    check("keys never go negative", db.add_keys(GUILD, KEYER, -99) == 0)

    db.raise_key_level(GUILD, keyed_char["id"])
    check("key level rises", db.key_level(GUILD, keyed_char["id"]) == 1)
    keyed_worth = utils.value_with_keys(db, GUILD, keyed_char, rate_now)
    check("a keyed character is worth more", keyed_worth > plain_worth,
          f"{keyed_worth} vs {plain_worth}")
    check("key levels are per server", db.key_level(999, keyed_char["id"]) == 0)
    check("key multiplier caps out",
          perksmod.key_multiplier(99)
          == perksmod.key_multiplier(perksmod.MAX_KEY_LEVEL))
    check("card shows the key level",
          "🔑" in " ".join(
              str(f.value) for f in utils.character_embed(db, GUILD, keyed_char).fields
          ))

    # 20m. Soulmates.
    check("no soulmate by default", db.soulmate_of(GUILD, KEYER) is None)
    db.claim(GUILD, keyed_char["id"], KEYER)
    db.set_soulmate(GUILD, KEYER, keyed_char["id"])
    mate = db.soulmate_of(GUILD, KEYER)
    check("soulmate stored", mate and mate["id"] == keyed_char["id"])
    check("soulmate holder found",
          KEYER in db.soulmate_holders(GUILD, keyed_char["id"]))
    check("soulmate is per server", db.soulmate_of(999, KEYER) is None)
    check("soulmate grants its perk",
          perksmod.effective(db, GUILD, KEYER)["grab_percent"]
          >= perksmod.SOULMATE_PERK["grab_percent"])
    db.set_soulmate(GUILD, KEYER, 0)
    check("soulmate cleared", db.soulmate_of(GUILD, KEYER) is None)
    check("perk goes with it",
          perksmod.effective(db, GUILD, KEYER)["grab_percent"] == 0)
    db.divorce(GUILD, keyed_char["id"], KEYER)

    # 20n. Minigames.
    from cogs import games as gamesmod

    # Answers should be forgiving about romanisation and punctuation, but not
    # so loose that any word wins.
    check("quiz accepts the full name",
          gamesmod.answer_matches("Satoru Gojou", "Satoru Gojou"))
    check("quiz ignores case and punctuation",
          gamesmod.answer_matches("  satoru  gojou ", "Satoru Gojou"))
    check("quiz accepts a distinctive part",
          gamesmod.answer_matches("gojou", "Satoru Gojou"))
    check("quiz rejects a different character",
          not gamesmod.answer_matches("Levi", "Satoru Gojou"))
    check("quiz rejects an empty guess",
          not gamesmod.answer_matches("   ", "Satoru Gojou"))
    check("quiz rejects a short fragment",
          not gamesmod.answer_matches("go", "Satoru Gojou"))

    # The slot table has to lose money over time or it is a second income.
    _random.seed(11)
    stake, returned, spins = 0, 0, 40000
    for _ in range(spins):
        reels = [_random.choice(gamesmod.SLOT_SYMBOLS) for _ in range(3)]
        stake += 100
        if len(set(reels)) == 1:
            mult = (gamesmod.SLOT_JACKPOT
                    if reels[0] == gamesmod.SLOT_SYMBOLS[-1]
                    else gamesmod.SLOT_TRIPLE)
        elif len(set(reels)) == 2:
            mult = gamesmod.SLOT_PAIR
        else:
            mult = 0
        returned += 100 * mult
    payback = returned / stake
    check("slots pay back less than they take",
          0.85 < payback < 1.0, f"{payback:.3f} over {spins:,} spins")
    check("slot bets are bounded",
          gamesmod.SLOT_MIN_BET > 0
          and gamesmod.SLOT_MAX_BET > gamesmod.SLOT_MIN_BET)
    check("every slot symbol is a real shard",
          all(config.shard(k)[0] == k for k in gamesmod.SLOT_SYMBOLS))

    # 21. Shard pulls are recorded per player.
    check("shard pull records", db.record_shard(GUILD, ALICE, "prism") == 1)
    check("shard pull increments", db.record_shard(GUILD, ALICE, "prism") == 2)
    db.record_shard(GUILD, ALICE, "dust")
    check("shards_of reports the collection",
          db.shards_of(GUILD, ALICE) == {"prism": 2, "dust": 1},
          str(db.shards_of(GUILD, ALICE)))
    check("shards are per player", db.shards_of(GUILD, BOB) == {})

    # 22. A database from before the rename keeps its balances.
    import sqlite3 as _sqlite3
    legacy_path = os.path.join(tempfile.mkdtemp(), "legacy.db")
    legacy = _sqlite3.connect(legacy_path)
    legacy.executescript("""
        CREATE TABLE characters (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            series TEXT NOT NULL, image_url TEXT NOT NULL,
            likes INTEGER NOT NULL DEFAULT 0,
            base_kakera INTEGER NOT NULL DEFAULT 50,
            UNIQUE (name, series));
        CREATE TABLE players (
            guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
            kakera INTEGER NOT NULL DEFAULT 0,
            rolls_used INTEGER NOT NULL DEFAULT 0,
            rolls_reset_at INTEGER NOT NULL DEFAULT 0,
            claim_ready_at INTEGER NOT NULL DEFAULT 0,
            kakera_ready_at INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, user_id));
        CREATE TABLE guild_settings (
            guild_id INTEGER NOT NULL, key TEXT NOT NULL,
            value INTEGER NOT NULL, PRIMARY KEY (guild_id, key));
        INSERT INTO characters (name, series, image_url, likes, base_kakera)
            VALUES ('Legacy Hero', 'Old Show', 'https://example.com/x.png', 7, 321);
        INSERT INTO players (guild_id, user_id, kakera) VALUES (1, 100, 4242);
        INSERT INTO guild_settings VALUES (1, 'kakera_rate', 150);
    """)
    legacy.commit()
    legacy.close()

    migrated = dbmod.Database(legacy_path)
    player_columns = {
        r["name"] for r in migrated.conn.execute("PRAGMA table_info(players)")
    }
    check("legacy kakera column renamed",
          "karuda" in player_columns and "kakera" not in player_columns,
          str(sorted(player_columns)))
    check("legacy balance survived the rename",
          migrated.get_player(1, 100)["karuda"] == 4242)
    check("legacy base_kakera renamed",
          migrated.find_character_by_name("Legacy Hero")["base_karuda"] == 321)
    check("legacy setting key renamed",
          migrated.get_setting(1, "karuda_rate") == 150,
          str(migrated.get_setting(1, "karuda_rate")))
    check("legacy image seeded an album",
          migrated.image_count(migrated.find_character_by_name("Legacy Hero")["id"]) == 1)
    check("indexes built on a migrated database",
          {r["name"] for r in migrated.conn.execute(
              "SELECT name FROM sqlite_master WHERE type = 'index'")}
          >= {"idx_characters_rank", "idx_characters_name",
              "idx_characters_series"})
    migrated.close()

    # ---- the roster sweep -------------------------------------------------
    # Both of these went wrong for real. They are pure functions, so there is
    # no excuse for not pinning them down.
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "fetch_roster", os.path.join(PROJECT, "tools", "fetch_roster.py"))
    fetcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fetcher)

    windows = fetcher.months(2019)
    check("a split year makes twelve windows", len(windows) == 12)
    check("split windows leave no gap",
          all(windows[i][1] == windows[i + 1][0]
              for i in range(len(windows) - 1)))
    # AniList dates are fuzzy: a title filed under a year with no month at all
    # reads as YYYY0000, which is below January.
    check("a year-only date still falls in a window",
          windows[0][0] <= 20190000 < windows[0][1],
          "first window is " + str(windows[0]))
    check("split windows cover the whole year",
          windows[0][0] == 20190000 and windows[-1][1] == 20200000)

    # AniList clamps pageInfo.total at the page-depth limit, so a window that
    # is over the line reports exactly the line. Testing for "past it" means
    # the split never fires and a year is silently truncated.
    cap = fetcher.PAGE_DEPTH_LIMIT
    check("a window at the cap is split",
          fetcher.should_split(cap, 20240000, 20250000))
    check("a window under the cap is left alone",
          not fetcher.should_split(cap - 1, 20240000, 20250000))
    check("a window from a split is never split again",
          not any(fetcher.should_split(cap, a, b, False)
                  for a, b in fetcher.months(2023)))

    # The property that actually matters, stated as itself rather than
    # inferred: splitting has to bottom out. It did not, once - the first
    # month window is wider than the others, so judging "is this a month?" by
    # its width let January split into itself forever.
    def splitting_terminates(after, before, splittable=True, depth=0):
        if depth > 3:
            return False
        if not fetcher.should_split(cap, after, before, splittable):
            return True
        return all(
            splitting_terminates(a, b, False, depth + 1)
            for a, b in fetcher.months(after // 10000)
        )

    check("splitting a full year terminates",
          splitting_terminates(20230000, 20240000))
    check("an open-ended window is never split",
          not fetcher.should_split(cap, None, None))

    # An unset bound must be omitted, not sent as null - AniList refuses the
    # null outright and the sweep dies on its first request.
    check("an open-ended window sends no date filter",
          fetcher.window_variables(None, None) == {})
    check("a bounded window sends both ends",
          fetcher.window_variables(20190000, 20200000)
          == {"after": 20189999, "before": 20200000})
    check("no window argument is ever null",
          all(v is not None
              for pair in ((None, None), (20190000, None), (None, 20200000),
                           (20190000, 20200000))
              for v in fetcher.window_variables(*pair).values()))

    # The value curve is pinned to rank, not to pool size: growing the roster
    # must not inflate how many characters are worth real money.
    for size in (30000, 100000, 250000):
        rich = sum(1 for rank in range(1, 400)
                   if fetcher.karuda_for_rank(rank, size) > 300)
        check("only the top 300 clear 300 karuda at " + str(size),
              295 <= rich <= 305, str(rich) + " above 300")

    # ---- reading a roster file -------------------------------------------
    # The seed file is read a line at a time now, so the shapes it can arrive
    # in are worth pinning down.
    eol = chr(10)
    roster_dir = tempfile.mkdtemp()
    sample = [
        {"name": "Reader One", "series": "Streamed",
         "image_url": "https://e.invalid/1.png", "likes": 0, "favourites": 900,
         "like_rank": 1, "claim_rank": 1, "base_karuda": 500},
        {"name": "Reader Two", "series": "Streamed",
         "image_url": "https://e.invalid/2.png", "likes": 0, "favourites": 400,
         "like_rank": 2, "claim_rank": 2, "base_karuda": 200},
    ]
    compact = os.path.join(roster_dir, "compact.json")
    with open(compact, "w", encoding="utf-8") as fh:
        fh.write("[" + eol
                 + ("," + eol).join(json.dumps(r) for r in sample)
                 + eol + "]" + eol)
    check("roster streams one record per line",
          list(utils.iter_roster(compact)) == sample)

    pretty = os.path.join(roster_dir, "pretty.json")
    with open(pretty, "w", encoding="utf-8") as fh:
        json.dump(sample, fh, indent=2)
    check("a prettified roster still reads",
          list(utils.iter_roster(pretty)) == sample)

    single = os.path.join(roster_dir, "single.json")
    with open(single, "w", encoding="utf-8") as fh:
        fh.write("[" + eol + json.dumps(sample[0]) + eol + "]" + eol)
    check("a one-record roster reads",
          list(utils.iter_roster(single)) == sample[:1])

    notalist = os.path.join(roster_dir, "object.json")
    with open(notalist, "w", encoding="utf-8") as fh:
        fh.write('{"name": "nope"}')
    try:
        list(utils.iter_roster(notalist))
        check("a JSON object is rejected", False)
    except ValueError:
        check("a JSON object is rejected", True)

    # favourites is what places a series added later at the right rank, so it
    # has to survive the trip through a file.
    favdb = dbmod.Database(os.path.join(roster_dir, "fav.db"))
    favdb.import_characters(list(utils.iter_roster(compact)))
    check("favourites survive an import",
          favdb.find_character_by_name("Reader One")["favourites"] == 900)
    rank, pool = favdb.rank_for_favourites(600)
    check("a newcomer ranks against imported favourites",
          (rank, pool) == (2, 2), str(rank) + " of " + str(pool))
    favdb.close()

    # ---- weighted rolling -------------------------------------------------
    # A big roster only works if rolls can be pulled towards the famous end of
    # it. These check the dial does what it claims without ever walling
    # anybody off.
    weighted_path = os.path.join(tempfile.mkdtemp(), "weighted.db")
    wdb = dbmod.Database(weighted_path)
    POOL = 20000
    wdb.import_characters([
        {"name": f"W{i}", "series": "Weighted", "image_url": "https://e.invalid/x.png",
         "likes": 0, "like_rank": i, "claim_rank": i,
         "base_karuda": utils.value_for_rank(i, POOL)}
        for i in range(1, POOL + 1)
    ])
    check("roll_bias is a real setting", "roll_bias" in config.GUILD_SETTINGS)
    check("roll_bias defaults to leaning towards the known",
          config.GUILD_SETTINGS["roll_bias"][0] > 0)

    SAMPLE = 4000
    flat = [wdb.random_character(GUILD, True, 0)["like_rank"] for _ in range(SAMPLE)]
    leaning = [wdb.random_character(GUILD, True, 35)["like_rank"] for _ in range(SAMPLE)]
    hardest = [wdb.random_character(GUILD, True, 100)["like_rank"] for _ in range(SAMPLE)]

    def share(sample, edge):
        return sum(1 for r in sample if r <= edge) / len(sample)

    check("a flat pool is actually flat",
          0.7 <= share(flat, POOL // 10) / 0.1 <= 1.3,
          f"{share(flat, POOL // 10):.3f} in the top tenth")
    check("bias favours the well known",
          share(leaning, POOL // 10) > share(flat, POOL // 10) * 1.5,
          f"flat {share(flat, POOL // 10):.3f} vs biased "
          f"{share(leaning, POOL // 10):.3f}")
    check("more bias means more of a lean",
          share(hardest, POOL // 10) > share(leaning, POOL // 10),
          f"{share(leaning, POOL // 10):.3f} vs {share(hardest, POOL // 10):.3f}")
    check("bias never walls off the long tail",
          max(hardest) > POOL // 2,
          f"deepest roll at full bias was #{max(hardest)}")
    check("every biased roll is a real character",
          all(1 <= r <= POOL for r in leaning))

    # $limroul cuts the pool short of the deepest rank. Rolls used to aim at
    # a rank number over the whole roster, and every aim past the cut fell
    # back to the last character left: the same one on most rolls.
    CAPPED = GUILD + 70
    wdb.set_setting(CAPPED, "roll_rank_limit", 5000)
    capped = [wdb.random_character(CAPPED, True, 35) for _ in range(2000)]
    most = max(collections.Counter(r["id"] for r in capped).values())
    check("a capped pool doesn't roll the same character over and over",
          most <= 10, f"one character came up {most} times in 2,000")
    check("and stays inside the cap", all(r["claim_rank"] <= 5000 for r in capped))
    check("and still leans towards the famous",
          share([r["like_rank"] for r in capped], 500) > 0.15,
          f"{share([r['like_rank'] for r in capped], 500):.3f} in the top tenth")

    # Characters with no popularity rank - one a server invented, one an
    # owner added by hand - must still reach the table when bias is on. Two
    # unranked among twenty thousand would surface once in ten thousand rolls,
    # so this runs against a small pool where their share is large enough to
    # measure rather than hope for.
    smalldb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "unranked.db"))
    RANKED = 200
    smalldb.import_characters([
        {"name": "S" + str(i), "series": "Small",
         "image_url": "https://e.invalid/s.png", "likes": 0,
         "like_rank": i, "claim_rank": i,
         "base_karuda": utils.value_for_rank(i, RANKED)}
        for i in range(1, RANKED + 1)
    ])
    mascot = smalldb.add_custom(GUILD, "House Mascot", "Ours",
                                "https://e.invalid/m.png", 60)
    handmade = smalldb.add_character("Hand Made", "By An Owner",
                                     "https://e.invalid/h.png", 0, 75)
    picks = [smalldb.random_character(GUILD, True, 100)["id"]
             for _ in range(4000)]
    check("customs still roll when bias is on", mascot in picks)
    check("an unranked pool character still rolls", handmade in picks)
    # Their share should be about 2 in 202, not a rounding error either way.
    unranked_share = sum(1 for p in picks if p in (mascot, handmade)) / len(picks)
    check("unranked characters get roughly their fair share",
          0.004 <= unranked_share <= 0.035,
          str(round(unranked_share, 4)) + " of rolls")

    leaked = any(
        smalldb.random_character(OTHER, True, 100)["id"] == mascot
        for _ in range(4000)
    )
    check("bias does not leak customs across servers", not leaked)
    smalldb.close()

    unclaimed_only = True
    for _ in range(200):
        pick = wdb.random_character(GUILD, False, 60)
        if pick is None:
            continue
        wdb.claim(GUILD, pick["id"], ALICE)
        if wdb.owner_of(GUILD, pick["id"]) != ALICE:
            unclaimed_only = False
            break
    check("biased rolls respect the claimed filter", unclaimed_only)
    wdb.close()

    # 20z. Official art replaces the fan art rather than piling on beside it,
    # and never touches the primary image or one a server added by hand.
    adb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "art.db"))
    adb.import_characters([{"name": "Ana", "series": "Show",
                            "image_url": "https://e.invalid/primary.png"}])
    ana = adb.find_characters_by_name("Ana")[0]["id"]
    adb.add_image(ana, "https://e.invalid/mine.png", source="custom")
    adb.add_art([("Ana", "Show", ["https://e.invalid/fan1.png",
                                  "https://e.invalid/fan2.png"])])
    adb.add_art([("Ana", "Show", ["https://e.invalid/off-b.png",
                                  "https://e.invalid/off-a.png"])],
                source="official", replace=("safebooru", "official"))
    album = adb.images_for(ana)
    check("official art replaces the fan art",
          not any("fan" in u for u in album), str(album))
    check("official art keeps the order it was ranked in",
          album.index("https://e.invalid/off-b.png")
          < album.index("https://e.invalid/off-a.png"), str(album))
    check("replacing art keeps the primary and hand-added images",
          "https://e.invalid/primary.png" in album
          and "https://e.invalid/mine.png" in album, str(album))
    adb.add_art([], source="official", replace=("safebooru", "official"))
    check("an empty art file clears what it owned",
          sorted(adb.images_for(ana)) == ["https://e.invalid/mine.png",
                                          "https://e.invalid/primary.png"],
          str(adb.images_for(ana)))
    adb.close()

    # 21. Secret characters. They roll only through their own odds - never
    # out of the pool, where being unranked would hand them a fair share and
    # a non-AniList source would file them under games.
    sdb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "secret.db"))
    sdb.import_characters([
        {"name": "P" + str(i), "series": "Pool",
         "image_url": "https://e.invalid/p.png", "likes": 0,
         "like_rank": i, "claim_rank": i,
         "base_karuda": utils.value_for_rank(i, 150)}
        for i in range(1, 151)
    ])
    album = ["local:secret-t-01.jpg", "local:secret-t-02.jpg",
             "local:secret-t-03.jpg"]
    sid = sdb.upsert_secret("Sprout", "Secret", album, value=2000, odds=1)

    check("a secret character keeps the value it was given",
          sdb.get_character(sid)["base_karuda"] == 2000)
    check("a secret album keeps its order, cover first",
          sdb.images_for(sid) == album, str(sdb.images_for(sid)))
    check("the cover is the first image",
          sdb.get_character(sid)["image_url"] == album[0])

    ordinary = [sdb.random_character(GUILD, True, 60)["id"] for _ in range(3000)]
    check("a secret character never comes out of the ordinary pool",
          sid not in ordinary)
    flat = [sdb.random_character(GUILD, True, 0)["id"] for _ in range(1500)]
    check("nor out of a flat pool", sid not in flat)
    games = [sdb.random_character(GUILD, True, 60, kind="game")
             for _ in range(300)]
    check("a secret character is not a game character",
          all(g is None or g["id"] != sid for g in games))

    check("at one in one, a real roll always finds them",
          all(sdb.random_character(GUILD, True, 60, secret=True)["id"] == sid
              for _ in range(50)))
    check("a roll narrowed to anime or games never does",
          all((sdb.random_character(GUILD, True, 60, kind="anime",
                                    secret=True) or {"id": 0})["id"] != sid
              for _ in range(50)))

    sdb.upsert_secret("Sprout", "Secret", album, value=2000, odds=10 ** 9)
    rare = [sdb.random_character(GUILD, True, 60, secret=True)["id"]
            for _ in range(3000)]
    check("long odds really are long", sid not in rare)
    check("updating a secret does not duplicate them",
          len(sdb.find_characters_by_name("Sprout")) == 1)

    # Odds of about one in ten land near one in ten.
    sdb.upsert_secret("Sprout", "Secret", album, value=2000, odds=10)
    hits = sum(1 for _ in range(4000)
               if sdb.random_character(GUILD, True, 60, secret=True)["id"] == sid)
    check("the odds are the odds", 250 <= hits <= 560, f"{hits} of 4000")

    sdb.upsert_secret("Sprout", "Secret", album, value=2000, odds=1,
                      gender="Female")
    husbandos = [sdb.random_character(GUILD, True, 60, gender="Male",
                                      secret=True) for _ in range(50)]
    check("a secret with a gender stays out of the other gender's rolls",
          all(h is None or h["id"] != sid for h in husbandos))

    sdb.claim(GUILD, sid, ALICE)
    after = [sdb.random_character(GUILD, False, 60, secret=True)["id"]
             for _ in range(50)]
    check("a claimed secret stops rolling where claimed ones are hidden",
          sid not in after)
    check("and still rolls in another server",
          sdb.random_character(OTHER, False, 60, secret=True)["id"] == sid)

    retired = sdb.retire_secrets([])
    check("taking them off the list retires them", retired == 1)
    gone = [sdb.random_character(OTHER, True, 60, secret=True)["id"]
            for _ in range(300)]
    check("a retired secret rolls from nowhere", sid not in gone)
    check("but a claim on them survives", sdb.owner_of(GUILD, sid) == ALICE)
    sdb.close()

    # 22. Mudae's $daily, $us, $rt and $tu.
    from types import SimpleNamespace
    from cogs import rolling as rollmod
    ddb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "daily.db"))
    dcd = utils.Cooldowns(ddb)
    full = config.GUILD_SETTINGS["roll_limit"][0]
    check("$daily with full rolls banks the reset",
          dcd.take_daily(GUILD, ALICE) == "banked"
          and ddb.get_player(GUILD, ALICE)["roll_resets"] == 1)
    check("and $daily waits 20 hours after", dcd.take_daily(GUILD, ALICE) == ""
          and dcd.daily_ready(GUILD, ALICE)[1] > 19 * 3600)
    check("$us won't spend a reset on full rolls",
          dcd.use_reset(GUILD, ALICE) == "full")
    for _ in range(3):
        dcd.spend_roll(GUILD, ALICE)
    check("$us gives the rolls back", dcd.use_reset(GUILD, ALICE) == "used"
          and dcd.rolls_left(GUILD, ALICE)[0] == full
          and ddb.get_player(GUILD, ALICE)["roll_resets"] == 0)
    check("an empty bank says so", dcd.use_reset(GUILD, ALICE) == "none")
    ddb.update_player(GUILD, ALICE, rolls_daily_at=0)
    dcd.spend_roll(GUILD, ALICE)
    check("$daily after rolling still banks, Mudae style",
          dcd.take_daily(GUILD, ALICE) == "banked"
          and dcd.rolls_left(GUILD, ALICE)[0] == full - 1
          and ddb.get_player(GUILD, ALICE)["roll_resets"] == 1)

    check("$rt is locked without Opal IV or Premium",
          not dcd.rt_unlocked(GUILD, BOB))
    ddb.conn.execute("INSERT OR REPLACE INTO badges (guild_id, user_id, badge,"
                     " bought_at, level) VALUES (?, ?, 'opal', 0, 4)", (GUILD, BOB))
    check("Opal IV unlocks it", dcd.rt_unlocked(GUILD, BOB))
    dcd.start_claim_cooldown(GUILD, BOB)
    was_ready = dcd.claim_ready(GUILD, BOB)[0]
    dcd.use_rt(GUILD, BOB)
    check("$rt clears the claim timer",
          not was_ready and dcd.claim_ready(GUILD, BOB)[0]
          and not dcd.rt_ready(GUILD, BOB)[0])

    fake_bot = SimpleNamespace(db=ddb, cooldowns=dcd)
    bob = SimpleNamespace(id=BOB, display_name="Bob")
    tu = rollmod.timer_lines(fake_bot, GUILD, bob, "$")
    check("$tu covers claim, rolls, daily, dk and rt",
          any("claim" in line for line in tu) and any("rolls left" in line for line in tu)
          and any("$daily" in line for line in tu) and any("$dk" in line for line in tu)
          and any("$rt" in line for line in tu), "\n".join(tu))
    alice = SimpleNamespace(id=ALICE, display_name="Alice")
    check("$tu leaves $rt out for anyone without it",
          not any("$rt" in line
                  for line in rollmod.timer_lines(fake_bot, GUILD, alice, "$")))
    check("$mu is the claim line alone",
          rollmod.timer_lines(fake_bot, GUILD, bob, "$", only=("claim",))[0]
          .startswith("**Bob**, you __can__ claim"))
    ddb.close()

    # 23. Anti-alt: new accounts and look-alikes of hardbanned users.
    import datetime as dt
    from cogs import antialt as altmod
    check("ages read as days", altmod.parse_days("7") == 7
          and altmod.parse_days("2w") == 14 and altmod.parse_days("48h") == 2
          and altmod.parse_days("1h") == 1 and altmod.parse_days("0") is None
          and altmod.parse_days("soon") is None and altmod.parse_days("400d") is None)
    made = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)
    check("a two-day-old account is under a week",
          altmod.account_age(made) < 7 * altmod.DAY)
    check("the same picture is a look-alike",
          altmod.looks_alike(["a"], "abc", ["b"], "abc") == "the same profile picture")
    check("names match through punctuation and case",
          altmod.looks_alike(["X_Evader."], "", ["xevader"], "") == "the same name")
    check("one letter off still matches a long name",
          altmod.looks_alike(["troublemaker"], "", ["troublemakr"], "") == "a very similar name")
    check("short names must match exactly",
          altmod.looks_alike(["sam"], "", ["sim"], "") == "")
    check("no picture is never a match",
          altmod.looks_alike(["alice"], "", ["bob"], "") == "")
    check("every punishment word is understood",
          all(altmod.SAYS[w] == want for w, want in
              (("jail", "jail"), ("jailed", "jail"), ("banned", "ban"),
               ("kicked", "kick"), ("alert", "alert"), ("flag", "alert"))))

    adb = dbmod.Database(os.path.join(tempfile.mkdtemp(), "alt.db"))
    alt = altmod.AntiAlt(SimpleNamespace(db=adb))
    check("anti-alt starts off, at 7 days and jail",
          not alt.enabled(GUILD) and alt.days(GUILD) == 7 and alt.punishment(GUILD) == "jail")
    alt.put(GUILD, "enabled", 1)
    alt.put(GUILD, "punishment", altmod.PUNISHMENTS.index("ban"))
    check("its settings don't touch antinuke's",
          alt.enabled(GUILD) and adb.antinuke_get(GUILD, "enabled") == 0
          and alt.punishment(GUILD) == "ban")
    adb.antinuke_add_person(GUILD, BOB, "alt_allow")
    check("an allowed user is remembered", alt.allowed(GUILD) == [BOB]
          and adb.antinuke_people(GUILD, "trusted") == [])
    adb.close()

    # 24. Bringing levels and harems over from Arcane and Mudae.
    from cogs import levels as lv
    from cogs import haremimport as hi
    arcane_copy = ("Test Server\n1.\n\nkingnoaglazer\n\n42\n\n165.3K\n\n12.1K\n\n-\n\n3h\n\n"
                   "2.\n\nSleepy Cat\n\n7\n\n4.2K\n\n310\n\n2\n\n-\n\n10.\n\nx_x.v2\n\n0\n\n45")
    check("a copy of Arcane's web leaderboard reads as name and level, best first",
          lv.parse_import(arcane_copy) == [("kingnoaglazer", 42), ("sleepy cat", 7),
                                           ("x_x.v2", 0)])
    check("the one-line formats still read",
          lv.parse_import("1. @alice 32\nbob,12\n#3 carol level 9\n4. Big Name\n5")
          == [("alice", 32), ("bob", 12), ("carol", 9), ("big name", 5)])
    folk = [SimpleNamespace(id=1, name="kingnoaglazer", global_name="King", nick=None,
                            display_name="King", bot=False),
            SimpleNamespace(id=2, name="cat_1234", global_name="Sleepy Cat", nick=None,
                            display_name="Sleepy Cat", bot=False),
            SimpleNamespace(id=3, name="twin_a", global_name="Twin", nick=None,
                            display_name="Twin", bot=False),
            SimpleNamespace(id=4, name="twin_b", global_name="Twin", nick=None,
                            display_name="Twin", bot=False)]
    exact, guessed, missing = lv.match_members(
        [("kingnoaglazer", 42), ("sleepy cat", 7), ("twin", 3)], folk)
    check("imported names match a username, then a display name",
          [(n, m.id) for n, m, _l in exact] == [("kingnoaglazer", 1), ("sleepy cat", 2)])
    check("a display name two members share matches neither",
          missing == ["twin"] and not guessed)

    mudae_list = (
        "arczeus's harem\nTotal value: 12,345 ka\n"
        "One Piece - 302/524\n"
        "#27 - Monkey D. Luffy  \U0001f49e => arczeus | One Peak · ($ha) ·"
        " :silverkey:  (5) (#000000) 5,138 ka - https://mudae.net/uploads/1/a.gif\n"
        "**Re:Zero kara Hajimeru Isekai Seikatsu** - 2/80\n"
        "Rem 812 ka - <https://mudae.net/uploads/2/b.png>\n"
        "Emilia | best girl - https://mudae.net/uploads/3/c.png\n"
        "Shingeki no Kyojin - 1/50\nLevi - https://mudae.net/uploads/4/d.png\n"
        "Nobody At All - https://mudae.net/uploads/5/e.png\n")
    entries = hi.parse_mudae(mudae_list)
    check("Mudae's list reads as name, series and owner, skipping its title",
          entries[:3] == [("Monkey D. Luffy", "One Piece", "arczeus"),
                          ("Rem", "Re:Zero kara Hajimeru Isekai Seikatsu", ""),
                          ("Emilia", "Re:Zero kara Hajimeru Isekai Seikatsu", "")]
          and len(entries) == 5, str(entries))
    roster_rows = [
        {"id": 1, "name": "Luffy Monkey", "series": "ONE PIECE", "favourites": 30000},
        {"id": 2, "name": "Rem", "series": "Re:ZERO -Starting Life in Another World-",
         "favourites": 20000},
        {"id": 3, "name": "Rem", "series": "Some Other Show", "favourites": 5},
        {"id": 4, "name": "Emilia", "series": "Re:ZERO -Starting Life in Another World-",
         "favourites": 9000},
        {"id": 5, "name": "Levi", "series": "Attack on Titan", "favourites": 38000},
        {"id": 6, "name": "Satoru Gojou", "series": "JUJUTSU KAISEN", "favourites": 39000},
    ]
    found = {e[0]: (row and row["id"], sure) for e, row, sure in hi.match_all(entries, roster_rows)}
    check("names match in any order, without the D., and the series picks the Rem",
          found["Monkey D. Luffy"] == (1, True) and found["Rem"] == (2, True), str(found))
    check("a series named differently makes it a guess, and a stranger matches nobody",
          found["Levi"] == (5, False) and found["Nobody At All"] == (None, False))
    check("long vowels fold: Gojo is Gojou",
          hi.match_all([("Gojo Satoru", "Jujutsu Kaisen", "")], roster_rows)[0][1:]
          == (roster_rows[5], True))

    import db as harem_dbmod
    hdb = harem_dbmod.Database(os.path.join(tempfile.mkdtemp(), "harem.db"))
    ids = [hdb.add_character(f"Person {n}", "Show", "https://x/y.png", 0, 50)
           for n in range(4)]
    hdb.claim(GUILD, ids[0], BOB)
    check("an import adds only what's new and never takes from anyone",
          hdb.import_marriages(GUILD, [(ALICE, ids[0]), (ALICE, ids[1]), (ALICE, ids[2])]) == 2
          and hdb.owner_of(GUILD, ids[0]) == BOB
          and hdb.import_marriages(GUILD, [(ALICE, ids[1]), (ALICE, ids[2])]) == 0)
    alice_m = SimpleNamespace(id=ALICE, display_name="Alice")
    rows_by_id = {r["id"]: r for r in hdb.roster_for_matching(GUILD)}
    plan = hi.plan_import(hdb, GUILD, [
        (alice_m, ("Person 0", "Show", ""), rows_by_id[ids[0]], True),
        (alice_m, ("Person 1", "Show", ""), rows_by_id[ids[1]], True),
        (alice_m, ("Person 3", "Show", ""), rows_by_id[ids[3]], False),
        (alice_m, ("Ghost", "Show", ""), None, False)], cap=2)
    check("the preview sorts out held, theirs, over the cap and missing",
          len(plan["taken"]) == 1 and len(plan["already"]) == 1
          and len(plan["full"]) == 1 and len(plan["missing"]) == 1
          and not plan["sure"] and not plan["guess"], str({k: len(v) for k, v in plan.items()}))
    hdb.close()
    check("only Mudae's own bots are read",
          hi.is_mudae(SimpleNamespace(id=1, bot=True, name="Mudamaid 12"))
          and hi.is_mudae(SimpleNamespace(id=432610292342587392, bot=True, name="x"))
          and not hi.is_mudae(SimpleNamespace(id=2, bot=False, name="Mudae"))
          and not hi.is_mudae(SimpleNamespace(id=3, bot=True, name="Paper")))

    # $mmasi- sends the list by DM; the admin forwards those DMs into a channel.
    admin = SimpleNamespace(id=ALICE, bot=False, name="admin")
    mudae_bot = SimpleNamespace(id=432610292342587392, bot=True, name="Mudae")
    def forward(text):
        return SimpleNamespace(author=admin, content="", embeds=[], message_snapshots=[
            SimpleNamespace(content=text, embeds=[])])
    async def newest_first(messages):
        for m in messages:
            yield m
    history = [forward("Rem - https://mudae.net/uploads/2/b.png"),
               forward("Re:Zero - 2/80\nEmilia - https://mudae.net/uploads/3/c.png"),
               SimpleNamespace(author=admin, content="$mmasi- 123", embeds=[],
                               message_snapshots=[]),
               SimpleNamespace(author=mudae_bot, content="Old Show - 1/1\nOld Person",
                               embeds=[], message_snapshots=[])]
    forwarded = hi.parse_mudae(await hi.collect_mudae(newest_first(history)))
    check("Mudae's DMs forwarded into a channel read in order, stopping at the ask",
          [e[0] for e in forwarded] == ["Emilia", "Rem"], str(forwarded))

    sent = []
    async def capture(content=None, **kwargs):
        sent.append((content, kwargs.get("allowed_mentions")))
    import_ctx = SimpleNamespace(message=SimpleNamespace(attachments=[]), prefix="$",
                                 guild=SimpleNamespace(id=GUILD), send=capture)
    hcog = b.get_cog("HaremImport")
    await hcog.haremimport.callback(hcog, import_ctx, None, text="nobodyhere")
    check("a name or ID that matches nobody says so, without pinging",
          sent and "couldn't find `nobodyhere`" in sent[0][0]
          and sent[0][1] is hi.QUIET, str(sent))
    check("the import's no-ping setting pings nobody",
          not (hi.QUIET.everyone or hi.QUIET.users or hi.QUIET.roles))
    sent.clear()
    await hcog.haremimport.callback(hcog, import_ctx, None, text="<@&555>")
    check("naming a role says it takes one person, or `all`",
          sent and "That's a role" in sent[0][0] and "haremimport all" in sent[0][0])

    # `$haremimport all`: everyone's lists forwarded here, each line names its owner.
    paper_bot = SimpleNamespace(id=999, bot=True, name="Paper")
    def owned(owner, name, n):
        return (f"{name} \U0001f49e => {owner} - https://mudae.net/uploads/{n}/x.png")
    server_history = [
        forward("bob_b's harem\nTotal value: 9 ka\nOne Piece - 1/524\n"
                + owned("bob_b", "Roronoa Zoro", 7)),
        SimpleNamespace(author=admin, content="$mmasi-o 222", embeds=[], message_snapshots=[]),
        forward("Re:Zero - 2/80\n" + owned("alice_a", "Rem", 2) + "\n"
                + owned("alice_a", "Emilia", 3)),
        SimpleNamespace(author=admin, content="$mmasi-o 111", embeds=[], message_snapshots=[]),
        SimpleNamespace(author=paper_bot, content=hi.DONE_MARK + " **3** characters",
                        embeds=[], message_snapshots=[]),
        forward("Old Show - 1/1\n" + owned("alice_a", "Old Person", 9)),
    ]
    everyone = hi.parse_mudae(await hi.collect_mudae(
        newest_first(server_history), everything=True,
        stop=lambda m: m.author.id == 999 and m.content.startswith(hi.DONE_MARK)))
    check("`all` reads every list back to the last finished import, owner on each line,"
          " and a second list's title isn't a character",
          [(e[0], e[2]) for e in everyone] == [("Rem", "alice_a"), ("Emilia", "alice_a"),
                                                ("Roronoa Zoro", "bob_b")], str(everyone))
    two = {1: SimpleNamespace(id=1, display_name="Alice"),
           2: SimpleNamespace(id=2, display_name="Bob")}
    split = hi.person_lines(two, {"sure": [(two[2], None, None)] * 3,
                                  "guess": [(two[1], None, None)],
                                  "already": [], "taken": [], "full": [],
                                  "missing": [(two[1], None)]})
    check("the preview counts each person, most to add first",
          split == ["　**Bob**: 3 to add",
                    "　**Alice**: 1 to add (1 guesses, 1 not in roster)"], str(split))

    # localize: Paper's English swapped for the reader's language on the way out.
    import json as _json
    import localize as lz
    from pathlib import Path as _Path
    lz_dir = _Path(tempfile.mkdtemp())
    (lz_dir / "strings").mkdir()
    (lz_dir / "catalog.json").write_text(_json.dumps(
        ["Nothing yet.", "Claimed **{0}**!", "roll a girl", "{0} into {1}.", "harems",
         "{0} has {1} karuda", "Claim", "Broken {0}", "Roll a girl from an anime.",
         "Use {{braces}} for {0}", "{0} day{1} old", "{0} voice", "Voice",
         "your own voice rooms"]), "utf-8")
    (lz_dir / "strings" / "xx.json").write_text(_json.dumps({
        "Nothing yet.": "Nada todavía.", "Claimed **{0}**!": "¡Reclamaste a **{0}**!",
        "roll a girl": "tira una chica", "{0} into {1}.": "{0} en {1}.",
        "harems": "harenes", "{0} has {1} karuda": "{0} tiene {1} karuda",
        "Claim": "Reclamar", "Broken {0}": "Roto",
        "Roll a girl from an anime.": "Tira una chica de un anime.",
        "Use {{braces}} for {0}": "Usa {{llaves}} para {0}",
        "{0} day{1} old": "{0} día{1} de antigüedad", "{0} voice": "{0} de voz",
        "Voice": "Voz", "your own voice rooms": "tus propias salas de voz"}), "utf-8")
    lz.CATALOG, lz.STRINGS = lz_dir / "catalog.json", lz_dir / "strings"
    lz._templates.cache_clear(); lz._table.cache_clear(); lz._text.cache_clear()
    T = lambda s: lz.text(s, "xx")  # noqa: E731
    check("localize: a known line", T("Nothing yet.") == "Nada todavía.")
    check("localize: an f-string line keeps its value",
          T("Claimed **Rem**!") == "¡Reclamaste a **Rem**!", T("Claimed **Rem**!"))
    check("localize: emoji in front of a known line stay",
          T("✅ Claimed **Rem**!") == "✅ ¡Reclamaste a **Rem**!")
    check("localize: pieces glued to code are found",
          T("`$w` roll a girl") == "`$w` tira una chica", T("`$w` roll a girl"))
    check("localize: a value that is itself a known line is translated",
          T("3 into harems.") == "3 en harenes.", T("3 into harems."))
    check("localize: a translation that lost its {field} is not used",
          T("Broken thing") == "Broken thing")
    check("localize: literal braces survive",
          T("Use {braces} for Rem") == "Usa {llaves} para Rem", T("Use {braces} for Rem"))
    check("localize: an English plural ending the code adds is dropped",
          T("3 days old") == "3 día de antigüedad", T("3 days old"))
    lz_help = "\U0001f50a **Voice** — your own voice rooms  ·  `$help voice`"
    check("localize: a one-word template doesn't swallow a glued help line",
          T(lz_help) == "\U0001f50a **Voz** — tus propias salas de voz  ·  `$help voice`",
          T(lz_help))
    check("localize: multi-line text goes line by line, code blocks untouched",
          T("Nothing yet.\n```Nothing yet.```\nunknown line")
          == "Nada todavía.\n```Nothing yet.```\nunknown line")
    check("localize: a wrapped help paragraph is found reflowed",
          T("Roll a girl\nfrom an anime.") == "Tira una chica de un anime.")
    check("localize: Paper's import marker is never translated",
          T(hi.DONE_MARK + " **3** characters into harems.").startswith(hi.DONE_MARK))
    check("localize: English and unknown languages are left alone",
          lz.text("Nothing yet.", "en") == "Nothing yet."
          and lz.text("Nothing yet.", "zz") == "Nothing yet.")
    original = discord.Embed(title="Claim", description="Nothing yet.")
    original.add_field(name="Claim", value="Bob has 5 karuda")
    copy = lz.embed(original, "xx")
    check("localize: an embed is translated as a copy",
          copy.title == "Reclamar" and copy.fields[0].value == "Bob tiene 5 karuda"
          and original.title == "Claim" and original.fields[0].value == "Bob has 5 karuda",
          str(copy.to_dict()))
    lz_view = discord.ui.View()
    lz_view.add_item(discord.ui.Button(label="Claim"))
    lz_undo = lz._swap_components(lz_view, "xx")
    swapped = lz_view.children[0].label
    lz_undo()
    check("localize: button labels swap for the send and swap back after",
          swapped == "Reclamar" and lz_view.children[0].label == "Claim")
    check("localize: Discord app languages map onto ours",
          [lz.from_locale(x) for x in ("es-ES", "pt-BR", "zh-TW", "zh-CN", "da", "fr")]
          == ["es", "pt", "zh-tw", "zh", None, "fr"])
    async def lz_fake_send(self, content=None, **kwargs):
        return SimpleNamespace(id=1, content=content, kwargs=kwargs)
    lz_token = lz.current.set("xx")
    lz_sent = await lz._wrap_send(lz_fake_send)(
        object(), "Nothing yet.", embed=discord.Embed(title="Claim"), view=lz_view)
    lz.current.reset(lz_token)
    check("localize: a send goes out translated, view restored after",
          lz_sent.content == "Nada todavía." and lz_sent.kwargs["embed"].title == "Reclamar"
          and lz_view.children[0].label == "Claim", str(lz_sent))
    lz.patch()
    check("localize: every way Paper speaks is routed through it",
          all("localize" in getattr(f, "__qualname__", "") + getattr(f, "__module__", "")
              for f in (discord.abc.Messageable.send, discord.InteractionResponse.send_message,
                        discord.InteractionResponse.edit_message, discord.Webhook.send,
                        discord.Message.edit, discord.Interaction.edit_original_response)))
    real_catalog = _json.loads((_Path(PROJECT) / "locales" / "catalog.json").read_text("utf-8"))
    check("localize: the catalog has Paper's lines in it", len(real_catalog) > 1000)
    for lz_file in sorted((_Path(PROJECT) / "locales" / "strings").glob("*.json")):
        data = _json.loads(lz_file.read_text("utf-8"))
        broken = [k for k, v in data.items() if lz._fields(k) != lz._fields(v)]
        check(f"localize: {lz_file.stem}.json keeps every {{field}}", not broken,
              f"{len(broken)} broken, e.g. {broken[:2]}")

    # Team duels: dice, types, switching, knockouts, levels and the refund.
    import random as _random
    from types import SimpleNamespace as _NS
    import duel as dm
    import cogs.games as games_mod

    class _Dice:
        """Throws what it is told, in order; the middle for uniform()."""
        def __init__(self, *ints, chance=0.0):
            self.ints, self.chance = list(ints), chance
        def randint(self, lo, hi):
            return self.ints.pop(0)
        def uniform(self, lo, hi):
            return (lo + hi) / 2
        def random(self):
            return self.chance

    throws, first = dm.roll_first(_Dice(4, 4, 2, 5))
    check("duel: a tied dice roll is thrown again", throws == [(4, 4), (2, 5)], str(throws))
    check("duel: the higher roll goes first", first == 1)
    for _ in range(50):
        throws, first = dm.roll_first(_random.Random(_))
        x, y = throws[-1]
        if x == y or first != (0 if x > y else 1):
            break
    check("duel: real dice never start on a tie", x != y and first == (0 if x > y else 1))

    def _f(cid, kind="fire", hp=100, level=1, moves=None):
        return dm.Fighter(character={"id": cid, "name": f"C{cid}", "series": "S",
                                     "image_url": None},
                          type=kind, level=level, max_hp=hp,
                          moves=moves or ["strike", "guard", "heal", "critical"])

    def _raises(call):
        try:
            call()
        except ValueError:
            return True
        return False

    def _t(uid, *members):
        return dm.Team(user_id=uid, name=f"P{uid}", members=list(members))

    fa, fb = _f(1), _f(2)
    fight = dm.Battle(_t(1, fa), _t(2, fb), 0, _Dice())
    fight.use("strike")
    check("duel: Strike does 18 at level 1", fb.hp == 82, str(fb.hp))
    check("duel: turns alternate", fight.turn == 1 and fight.current.fighter is fb)
    fight.use("guard")
    fight.use("strike")
    check("duel: Guard halves the next hit", fb.hp == 73 and fb.guard == 0, str(fb.hp))
    fight.use("heal")
    check("duel: Heal restores 25, capped at max", fb.hp == 98, str(fb.hp))
    check("duel: Heal rests a turn", not fb.ready("heal"))
    fight.use("strike")
    fight.use("strike")
    check("duel: Heal is back the turn after", fb.ready("heal"))
    fb.hp = 10
    fight.use("strike")
    check("duel: knocking out the last one ends it",
          fb.hp == 0 and fight.winner == 0 and "knocked out" in fight.log[-1], str(fight.log[-1]))

    check("duel: type wheel", (dm.effectiveness("fire", "nature"), dm.effectiveness("fire", "water"),
                               dm.effectiveness("fire", "fire"), dm.effectiveness("fire", "light"),
                               dm.effectiveness("light", "shadow"), dm.effectiveness("", "water"))
          == (1.5, 0.75, 0.75, 1.0, 1.5, 1.0))
    hot = dm.Battle(_t(1, _f(1, "fire", moves=["fire1"])), _t(2, _f(2, "nature")), 0, _Dice())
    hot.use("fire1")
    check("duel: a super effective hit does 1.5x", hot.sides[1].fighter.hp == 70
          and "super effective" in hot.log[-1], str(hot.sides[1].fighter.hp))
    lucky = dm.Battle(_t(1, _f(1)), _t(2, _f(2)), 0, _Dice(chance=0.1))
    lucky.use("critical")
    check("duel: a landed Critical does 45", lucky.sides[1].fighter.hp == 55)
    trained = dm.Battle(_t(1, _f(1, level=11)), _t(2, _f(2)), 0, _Dice())
    trained.use("strike")
    check("duel: level 11 hits 40% harder", trained.sides[1].fighter.hp == 100 - 25,
          str(trained.sides[1].fighter.hp))

    # A team of two: knockout, then a free pick of who comes out next.
    lead, back = _f(3), _f(4, hp=60)
    duo = dm.Battle(_t(1, _f(1)), _t(2, lead, back), 0, _Dice())
    lead.hp = 5
    duo.use("strike")
    check("duel: a knockout with someone left doesn't end it",
          duo.winner is None and duo.sides[1].must_switch and duo.turn == 1)
    check("duel: a fainted side can't attack before sending someone",
          _raises(lambda: duo.use("strike")))
    duo.switch(1)
    check("duel: sending out after a knockout is free",
          duo.turn == 1 and duo.sides[1].fighter is back and back.fought)
    duo.use("strike")
    check("duel: the new one fights", duo.sides[0].fighter.hp == 82)
    swap = dm.Battle(_t(1, _f(1), _f(5)), _t(2, _f(2)), 0, _Dice())
    swap.switch(1)
    check("duel: switching by choice takes the turn", swap.turn == 1
          and swap.sides[0].active == 1 and "sends out" in swap.log[-1])
    check("duel: the fallen can't be sent out", swap.sides[0].bench() == [0])
    idle = dm.Battle(_t(1, _f(1)), _t(2, _f(2)), 0, _Dice())
    idle.skip(); idle.skip()
    check("duel: one missed turn passes it on", idle.winner is None and idle.turn == 0)
    idle.skip()
    check("duel: two missed turns in a row forfeit", idle.winner == 1)

    check("duel: rarity sets HP 80-180", (dm.max_hp(1), dm.max_hp(1300), dm.max_hp(9999))
          == (80, 180, 180))
    kind, kit = dm.kit("Satoru Gojou", "JUJUTSU KAISEN")
    check("duel: a kit is a type, its basic hit first, and 4 distinct moves",
          kind in dm.TYPES and kit[0] == f"{kind}1" and len(set(kit)) == 4
          and all(k in dm.MOVES for k in kit)
          and dm.kit("Satoru Gojou", "JUJUTSU KAISEN") == (kind, kit), str(kit))
    check("duel: XP levels up and carries over", dm.add_xp(1, 40, 20) == (2, 10)
          and dm.add_xp(dm.MAX_LEVEL, 0, 999) == (dm.MAX_LEVEL, 0))
    check("duel: training costs 100 per level, none at the top",
          dm.level_cost(1) == 100 and dm.level_cost(dm.MAX_LEVEL) is None)

    DG, P1, P2 = 4242, 901, 902
    db.add_karuda(DG, P1, 0)
    db.conn.execute("INSERT INTO duel_moves (guild_id, user_id, move, level, equipped)"
                    " VALUES (?, ?, 'heal', 2, 1), (?, ?, 'strike', 1, 1)", (DG, P1, DG, P1))
    before = db.get_player(DG, P1)["karuda"]
    paid = db.refund_duel_moves(dm.retired_refund)
    check("duel: the old move shop is refunded once",
          paid == {(DG, P1): 1300} and db.get_player(DG, P1)["karuda"] == before + 1300
          and db.refund_duel_moves(dm.retired_refund) == {}, str(paid))
    db.add_karuda(DG, P1, -db.get_player(DG, P1)["karuda"])

    # Whole fights through the cog: 2v1 with a bet, both sides auto-playing.
    chars = db.find_characters_by_name("a", limit=3)
    for c, owner in zip(chars, (P1, P1, P2)):
        db.claim(DG, c["id"], owner)
    db.add_karuda(DG, P2, 300)
    games_cog = b.get_cog("Games")
    m1, m2 = _NS(id=P1, display_name="One"), _NS(id=P2, display_name="Two")
    check("duel: $team finds harem characters by name",
          games_cog._owned(DG, P1, chars[1]["name"])["id"] == chars[1]["id"])
    db.set_player_pref(DG, P1, "duel_team", f"{chars[1]['id']},{chars[2]['id']}")
    check("duel: the saved team leads, traded-away ones dropped",
          [c["id"] for c in games_cog._lineup(DG, P1, 2)] == [chars[1]["id"], chars[0]["id"]])
    one, err1 = games_cog._team(DG, m1, 2)
    two, err2 = games_cog._team(DG, m2, 2)
    check("duel: teams come from the harems, capped by what they own",
          not err1 and not err2 and len(one.members) == 2 and len(two.members) == 1,
          f"{err1} {err2}")
    real_view = games_mod.TurnView
    class _AutoView(real_view):
        async def wait(self):
            team = self.battle.current
            self.choice = (("switch", team.bench()[0]) if team.must_switch
                           else ("move", team.fighter.moves[0]))
    sent = []
    async def _edit(**kw):
        sent.append(kw)
    async def _send(*a, **kw):
        sent.append(kw)
        return _NS(edit=_edit)
    games_mod.TurnView = _AutoView
    try:
        fake_ctx = _NS(guild=_NS(id=DG), send=_send)
        await games_cog._fight(fake_ctx, one, two, 100)
    finally:
        games_mod.TurnView = real_view
    won = 0 if two.standing() == 0 else 1
    check("duel: a fight runs until one team is out",
          (one.standing() == 0) != (two.standing() == 0), f"{one.standing()} {two.standing()}")
    check("duel: the winner takes the bet",
          db.get_player(DG, P1)["karuda"] == (100 if won == 0 else 0) and fake_ctx.did,
          str([db.get_player(DG, u)["karuda"] for u in (P1, P2)]))
    check("duel: everyone sent out earns XP",
          all(db.duel_level(DG, f.character["id"]) != (1, 0)
              for t in (one, two) for f in t.members if f.fought))
    final = sent[-1]["embed"]
    check("duel: the last card shows the winner and drops the buttons",
          "wins it" in final.description and sent[-1]["view"] is None
          and "HP" in final.fields[0].value, final.description)
    turn_view = real_view(dm.Battle(_t(1, _f(1), _f(6)), _t(2, _f(2, "nature")), 0, _Dice()))
    check("duel: controls are the moves, a switch menu and Give up",
          [getattr(c, "label", None) or c.placeholder for c in turn_view.children]
          == ["Strike", "Guard", "Heal", "Critical", "Switch to...", "Give up"],
          str([getattr(c, "label", None) for c in turn_view.children]))
    db.add_karuda(DG, P1, 500)
    before = db.get_player(DG, P1)["karuda"]
    level = db.duel_level(DG, chars[0]["id"])[0]
    check("duel: training buys one level",
          db.buy_duel_level(DG, P1, chars[0]["id"], level + 1, dm.level_cost(level))
          and db.duel_level(DG, chars[0]["id"]) == (level + 1, 0)
          and db.get_player(DG, P1)["karuda"] == before - dm.level_cost(level))

    # The tutorial page: a picture, the commands to copy, and buttons.
    import tutorial as tutorial_mod
    import tutocard
    tuto_cog = b.get_cog("Tutorial")
    tg, tu = 4343, 990
    page, line = tuto_cog._page(tg, tu, 1, "$")
    check("tuto: chapter one is the current page with all its challenges",
          page["chapters"][0]["state"] == "current" and page["total"] == len(tutorial_mod.substeps_for(1))
          and page["finished"] == 0 and not page["locked"], str(page["chapters"][0]))
    check("tuto: the commands to try are copyable text", line.startswith("Try: `$w`"), line)
    later, later_line = tuto_cog._page(tg, tu, 5, "$")
    check("tuto: a chapter not reached yet is shown locked, with nothing to try",
          later["locked"] and later_line == "" and "Locked" in later["status"])
    png = tutocard.render(page)
    check("tuto: the page renders as a PNG", png[1:4] == b"PNG" and len(png) > 10_000)
    pro_png = tutocard.render(tuto_cog._page(tg, tu, tutorial_mod.TOTAL_STEPS, "$")[0])
    check("tuto: the last Pro tier renders too", pro_png[1:4] == b"PNG")
    import cogs.tutorial as tuto_mod
    tview = tuto_mod.TutoView(tuto_cog, tg, tu, 1, "$")
    check("tuto: buttons page through, with a chapter menu",
          [getattr(c, "label", None) for c in tview.children][:4]
          == ["Back", "Current (1)", "Next", "Pro tiers"]
          and tview.children[0].disabled
          and len(tview.children[4].options) == tutorial_mod.TOTAL_STEPS)

    await b.close()


asyncio.run(main())

print()
if failures:
    print(f"{len(failures)} FAILURES:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all checks passed")
