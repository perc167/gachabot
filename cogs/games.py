"""Minigames.

Three of them, each doing a different job. The quiz is a faucet that rewards
knowing the roster; slots are a sink with a house edge; duels move karuda
between players without creating any, and training duel characters is a sink.
"""
import asyncio
import random
import re
import typing
import unicodedata

import discord
from discord.ext import commands

import config
import duel
import utils
from views import Confirm

QUIZ_SECONDS = 45
# Only reasonably well-known characters, or nobody ever gets one right.
QUIZ_RANK_CEILING = 4000

# A player who walks away loses the turn; two in a row loses the duel.
TURN_SECONDS = 60

SLOT_MIN_BET = 50
SLOT_MAX_BET = 10000
# Six symbols, evenly weighted. Three of a kind pays 10x, three of the last
# symbol pays 25x, two of a kind returns 1.4x. That works out at roughly a
# 7% house edge, so the table is a sink rather than a second income.
SLOT_SYMBOLS = ["dust", "verdite", "aurum", "ember", "azure", "obsidian"]
SLOT_TRIPLE = 10
SLOT_JACKPOT = 25
SLOT_PAIR = 1.4


def simplify(text: str) -> str:
    """Lowercase, strip accents and punctuation, for comparing answers."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-z0-9 ]", "", text.lower())
    # Collapse runs of spaces too, or "satoru  gojou" is marked wrong for a
    # stray keystroke.
    return re.sub(r"\s+", " ", text).strip()


def answer_matches(guess: str, name: str) -> bool:
    """Accept the full name, or any single distinctive part of it.

    'Gojou' should count for 'Satoru Gojou' - making people type the exact
    romanisation would turn a guessing game into a spelling test.
    """
    guess, target = simplify(guess), simplify(name)
    if not guess:
        return False
    if guess == target:
        return True
    parts = [p for p in target.split() if len(p) > 2]
    return guess in parts


class Games(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.running = set()  # channels with a quiz in flight
        self.dueling = set()  # players mid-fight, one duel each

    # ------------------------------------------------------------- quiz

    @commands.command(name="quiz", aliases=["q", "guess"])
    @commands.guild_only()
    async def quiz(self, ctx):
        """Name the character in the picture. First correct answer wins."""
        if ctx.channel.id in self.running:
            await ctx.send("A quiz is already running here.")
            return

        db = self.bot.db
        gid = ctx.guild.id
        character = None
        for _ in range(40):
            candidate = db.random_character(
                gid, include_claimed=True,
                bias=db.get_setting(gid, "roll_bias"),
            )
            if (
                candidate
                and candidate["image_url"]
                and candidate["like_rank"]
                and candidate["like_rank"] <= QUIZ_RANK_CEILING
            ):
                character = candidate
                break
        if not character:
            await ctx.send("No suitable character to ask about.")
            return

        rate = db.get_setting(gid, "karuda_rate")
        # Obscurer characters pay more, since they are harder to name.
        reward = 40 + int(utils.karuda_value(character, rate) * 0.25)

        embed = discord.Embed(
            title="Who is this?",
            description=f"From **{character['series']}**\n"
                        f"Type the name. {QUIZ_SECONDS} seconds.",
            colour=config.CARD_COLOUR,
        )
        await utils.have_art(character["image_url"])
        art = utils.art_on(embed, character["image_url"])
        embed.set_footer(text=f"Worth {reward:,} karuda")
        await ctx.send(embed=embed, **art)

        self.running.add(ctx.channel.id)
        try:
            def is_answer(message):
                return (
                    message.channel.id == ctx.channel.id
                    and not message.author.bot
                    and answer_matches(message.content, character["name"])
                )

            try:
                winner = await self.bot.wait_for(
                    "message", check=is_answer, timeout=QUIZ_SECONDS
                )
            except asyncio.TimeoutError:
                await ctx.send(
                    f"Time. It was **{character['name']}** ·"
                    f" {character['series']}."
                )
                return

            total = db.add_karuda(gid, winner.author.id, reward)
            await ctx.send(
                f"{winner.author.mention} got it — **{character['name']}**."
                f" +{reward:,} karuda (total {total:,})."
            )
        finally:
            self.running.discard(ctx.channel.id)

    # ------------------------------------------------------------ slots

    @commands.command(name="slots", aliases=["slot", "spin", "pokeslot"])
    @commands.guild_only()
    async def slots(self, ctx, bet: int = SLOT_MIN_BET):
        """Bet karuda on three reels."""
        db = self.bot.db
        gid = ctx.guild.id
        balance = db.get_player(gid, ctx.author.id)["karuda"]

        if not SLOT_MIN_BET <= bet <= SLOT_MAX_BET:
            await ctx.send(
                f"Bets run from {SLOT_MIN_BET:,} to {SLOT_MAX_BET:,}."
            )
            return
        if balance < bet:
            await ctx.send(f"You have {balance:,}, not {bet:,}.")
            return

        reels = [random.choice(SLOT_SYMBOLS) for _ in range(3)]
        icons = " ".join(utils.shard_icon(key) for key in reels)

        if len(set(reels)) == 1:
            multiplier = (
                SLOT_JACKPOT if reels[0] == SLOT_SYMBOLS[-1] else SLOT_TRIPLE
            )
            verdict = f"Three {config.shard(reels[0])[1]}"
        elif len(set(reels)) == 2:
            multiplier = SLOT_PAIR
            verdict = "A pair"
        else:
            multiplier = 0
            verdict = "Nothing"

        payout = int(bet * multiplier)
        net = payout - bet
        total = db.add_karuda(gid, ctx.author.id, net)
        ctx.did = True  # for the tutorial

        embed = discord.Embed(
            title=icons,
            description=f"**{verdict}**\n"
                        + (f"+{net:,} karuda" if net > 0 else
                           f"{net:,} karuda" if net else "broke even"),
            colour=config.CLAIMED_COLOUR if net > 0 else config.CARD_COLOUR,
        )
        embed.set_footer(text=f"Bet {bet:,} · balance {total:,}")
        await ctx.send(embed=embed)

    # ------------------------------------------------------------ duels

    async def cog_load(self):
        # The player-wide move shop was retired for per-character kits; pay
        # back everything spent on it. Deletes the rows, so it pays once.
        paid = self.bot.db.refund_duel_moves(duel.retired_refund)
        if paid:
            print(f"[duel] refunded {sum(paid.values()):,} karuda of retired"
                  f" duel moves to {len(paid)} players")

    def _owned(self, gid: int, user_id: int, name: str):
        """The character in this player's harem that `name` means, or None:
        an exact name first, then the start of one, then anywhere in one."""
        want = simplify(name)
        if not want:
            return None
        owned = self.bot.db.harem(gid, user_id, "karuda")
        for test in (lambda n: n == want, lambda n: n.startswith(want),
                     lambda n: want in n):
            hits = [c for c in owned if test(simplify(c["name"]))]
            if hits:
                return hits[0]
        return None

    def _saved_team(self, gid: int, user_id: int) -> list:
        """The ids of the player's $team, minus anyone traded away since."""
        db = self.bot.db
        saved = db.get_player_pref(gid, user_id, "duel_team")
        ids = [int(x) for x in saved.split(",") if x.isdigit()]
        return [i for i in ids if db.owner_of(gid, i) == user_id]

    def _lineup(self, gid: int, user_id: int, size: int) -> list:
        """Character rows for a team of `size`: their $team first, topped up
        with their showcase and then their most valuable."""
        db = self.bot.db
        owned = db.harem(gid, user_id, "karuda")
        by_id = {c["id"]: c for c in owned}
        order = self._saved_team(gid, user_id)
        showcase = db.showcase_of(gid, user_id)
        if showcase:
            order.append(showcase["id"])
        order += [c["id"] for c in owned]
        picked = []
        for cid in order:
            if cid in by_id and cid not in picked:
                picked.append(cid)
            if len(picked) == size:
                break
        return [by_id[cid] for cid in picked]

    def _fighter(self, gid: int, character) -> duel.Fighter:
        db = self.bot.db
        value = utils.value_with_keys(db, gid, character,
                                      db.get_setting(gid, "karuda_rate"))
        kind, moves = duel.kit(character["name"], character["series"])
        level, _ = db.duel_level(gid, character["id"])
        return duel.Fighter(
            character={"id": character["id"], "name": character["name"],
                       "series": character["series"],
                       "image_url": character["image_url"]},
            type=kind, level=level, max_hp=duel.max_hp(value), moves=moves,
        )

    def _team(self, gid: int, member, size: int):
        """(Team, error) for whoever `member` brings to a fight of `size`."""
        rows = self._lineup(gid, member.id, size)
        if not rows:
            return None, f"{member.display_name} has no characters to fight with."
        return duel.Team(user_id=member.id, name=member.display_name,
                         members=[self._fighter(gid, c) for c in rows]), None

    @commands.command(name="duel", aliases=["fight", "pokeduel", "battle"])
    @commands.guild_only()
    async def duel(self, ctx, member: discord.Member, *, terms: str = ""):
        """`$duel @someone [3v3] [bet]` — a Pokémon-style team fight."""
        db = self.bot.db
        gid = ctx.guild.id
        size, bet = duel.TEAM_DEFAULT, 0
        for word in terms.lower().replace(",", "").split():
            versus = re.fullmatch(r"(\d+)v(\d+)", word)
            if versus:
                size = int(versus.group(1))
            elif word.isdigit():
                bet = int(word)
            else:
                await ctx.send(f"Try `{ctx.clean_prefix}duel @someone 3v3 500`:"
                               f" team size, then an optional bet.")
                return
        if not 1 <= size <= duel.TEAM_MAX:
            await ctx.send(f"Teams are 1 to {duel.TEAM_MAX} characters.")
            return
        if member.bot or member.id == ctx.author.id:
            await ctx.send("Pick a different person.")
            return
        busy = {ctx.author.id, member.id} & self.dueling
        if busy:
            await ctx.send(f"<@{busy.pop()}> is already in a duel.")
            return

        mine, error = self._team(gid, ctx.author, size)
        theirs, error = (None, error) if error else self._team(gid, member, size)
        if error:
            await ctx.send(error)
            return
        if bet:
            for who in (ctx.author, member):
                if db.get_player(gid, who.id)["karuda"] < bet:
                    await ctx.send(f"{who.display_name} cannot cover {bet:,}.")
                    return

        def roster(team):
            short = (f" *(only {len(team.members)})*"
                     if len(team.members) < size else "")
            return f"**{team.name}**{short}: " + " · ".join(
                f"{duel.TYPES[f.type]} {f.name} Lv{f.level}" for f in team.members)

        stakes = f" for **{bet:,}** karuda" if bet else ""
        view = Confirm({member.id})
        view.message = await ctx.send(
            f"{member.mention} — {ctx.author.display_name} challenges you to a"
            f" **{size}v{size}** duel{stakes}.\n{roster(mine)}\n{roster(theirs)}",
            view=view,
        )
        await view.wait()
        if view.declined_by or not view.accepted:
            await ctx.send("Duel declined.")
            return
        if bet and (db.get_player(gid, ctx.author.id)["karuda"] < bet
                    or db.get_player(gid, member.id)["karuda"] < bet):
            await ctx.send("Somebody can no longer cover the bet. Duel off.")
            return

        players = {ctx.author.id, member.id}
        if players & self.dueling:
            await ctx.send("One of you started another duel meanwhile.")
            return
        self.dueling |= players
        try:
            await self._fight(ctx, mine, theirs, bet)
        finally:
            self.dueling -= players

    async def _fight(self, ctx, a, b, bet: int):
        db = self.bot.db
        gid = ctx.guild.id
        throws, first = duel.roll_first()
        dice = "\n".join(
            f"🎲 {a.name} **{x}** · {b.name} **{y}**"
            + (" — tie, roll again" if x == y else "")
            for x, y in throws
        )
        battle = duel.Battle(a, b, first)
        battle.log.append(f"{battle.current.name} rolled higher and goes first.")

        shown = None

        async def card(last=4):
            """The embed, and fresh attachments only when someone new is out:
            a File holds an open buffer, so they are not made for nothing."""
            nonlocal shown
            urls = [t.fighter.character["image_url"] for t in battle.sides]
            files = None
            if urls != shown:
                shown, files = urls, []
                for url in urls:
                    if url:
                        await utils.have_art(url)
                        file = utils.art_file(url)
                        if file and file.filename not in {f.filename for f in files}:
                            files.append(file)
            art = [utils.art_reference(url) if url else None for url in urls]
            return duel_embed(battle, dice, art, last), files

        embed, files = await card()
        view = TurnView(battle)
        message = await ctx.send(embed=embed, view=view, files=files)
        while True:
            await view.wait()
            if battle.winner is None:  # None here unless they gave up
                if view.choice:
                    kind, what = view.choice
                    if kind == "switch":
                        battle.switch(what)
                    else:
                        battle.use(what)
                else:
                    battle.skip()
            if battle.winner is not None:
                break
            view = TurnView(battle)
            embed, files = await card()
            extra = {"attachments": files} if files is not None else {}
            await message.edit(embed=embed, view=view, **extra)

        winner, loser = battle.sides[battle.winner], battle.sides[1 - battle.winner]
        result = (f"🏆 **{winner.name}**'s team wins it with"
                  f" **{winner.fighter.name}** still standing!")
        if bet:
            # shortcut: the loser pays what they still hold at the end; their
            # balance is not held during the fight, so spending it mid-duel
            # shrinks the prize. Escrow it if that gets abused.
            paid = min(bet, db.get_player(gid, loser.user_id)["karuda"])
            db.add_karuda(gid, loser.user_id, -paid)
            db.add_karuda(gid, winner.user_id, paid)
            result += f" They take **{paid:,}** karuda from <@{loser.user_id}>."
        battle.log.append(result)

        # Battle XP for everyone who was sent out. shortcut: two accounts can
        # farm it against each other; cap XP per day if that shows up.
        for index, team in enumerate(battle.sides):
            gain = duel.XP_WIN if index == battle.winner else duel.XP_LOSS
            for fighter in team.members:
                if not fighter.fought:
                    continue
                level, xp = db.duel_level(gid, fighter.character["id"])
                new_level, new_xp = duel.add_xp(
                    level, xp, gain + duel.XP_KO * fighter.kos)
                db.set_duel_level(gid, fighter.character["id"], new_level, new_xp)
                if new_level > level:
                    battle.log.append(f"⬆️ **{fighter.name}** grew to Lv{new_level}!")
        battle.log = battle.log[-8:]
        embed, _ = await card(last=8)
        await message.edit(embed=embed,
                           view=None)
        ctx.did = True  # for the tutorial

    @commands.command(name="team", aliases=["duelteam"])
    @commands.guild_only()
    async def team(self, ctx, *, names: str = None):
        """`$team A, B, C` — who you send into duels, lead first."""
        db = self.bot.db
        gid = ctx.guild.id
        p = ctx.clean_prefix
        if names and names.strip().lower() in ("clear", "reset", "none"):
            db.set_player_pref(gid, ctx.author.id, "duel_team", "")
            await ctx.send("Team cleared: duels will send your showcase and"
                           " most valuable characters.")
            return
        if names:
            picked, missing = [], []
            for name in (n.strip() for n in names.split(",")):
                if not name:
                    continue
                character = self._owned(gid, ctx.author.id, name)
                if character is None:
                    missing.append(name)
                elif character["id"] not in picked:
                    picked.append(character["id"])
            if missing:
                await ctx.send("Not in your harem: " + ", ".join(
                    f"`{m}`" for m in missing) + ". Separate names with commas.")
                return
            if len(picked) > duel.TEAM_MAX:
                await ctx.send(f"A team holds {duel.TEAM_MAX} at most.")
                return
            db.set_player_pref(gid, ctx.author.id, "duel_team",
                               ",".join(map(str, picked)))

        rows = self._lineup(gid, ctx.author.id, duel.TEAM_MAX)
        if not rows:
            await ctx.send("You have no characters yet. Roll and claim some first.")
            return
        saved = len(self._saved_team(gid, ctx.author.id))
        lines = []
        for slot, row in enumerate(rows, 1):
            f = self._fighter(gid, row)
            moves = ", ".join(duel.MOVES[k].name for k in f.moves)
            mark = "" if slot <= saved else " *(auto)*"
            lines.append(f"`{slot}` {duel.TYPES[f.type]} **{f.name}** Lv{f.level}"
                         f" · {f.max_hp} HP{mark}\n   {moves}")
        embed = discord.Embed(
            title=f"{ctx.author.display_name}'s duel team",
            description="\n".join(lines)
            + f"\n\nThe first one leads. `{p}duel @someone 3v3` brings the first"
              f" three. `{p}team A, B, C` sets it, `{p}abilities <name>` shows a"
              f" kit, `{p}train <name>` levels one up.",
            colour=config.CARD_COLOUR,
        )
        await ctx.send(embed=embed)

    @commands.command(name="abilities", aliases=["moves", "kit"])
    @commands.guild_only()
    async def abilities(self, ctx, *, character: str = None):
        """`$abilities [character]` — their type, moves and level."""
        db = self.bot.db
        gid = ctx.guild.id
        if character:
            row = (self._owned(gid, ctx.author.id, character)
                   or db.find_character_by_name(character))
        else:
            rows = self._lineup(gid, ctx.author.id, 1)
            row = rows[0] if rows else None
        if not row:
            await ctx.send(f"No character matching `{character}`." if character
                           else "You have no characters yet.")
            return
        f = self._fighter(gid, row)
        level, xp = db.duel_level(gid, row["id"])
        beats = duel.STRONG[f.type]
        weak_to = [t for t, target in duel.STRONG.items() if target == f.type]
        lines = []
        for key in f.moves:
            move = duel.MOVES[key]
            lines.append(f"{move.emoji} **{move.name}** — {move.what}")
        cost = duel.level_cost(level)
        if cost:
            growth = (f"XP {xp}/{duel.xp_to_next(level)} to Lv{level + 1},"
                      f" or `{ctx.clean_prefix}train` for {cost:,} karuda.")
        else:
            growth = "Max level."
        embed = discord.Embed(
            title=f"{duel.TYPES[f.type]} {f.name} — Lv{level}",
            description=(
                f"**{f.type.title()}** type · **{f.max_hp} HP** (rarer = more)\n"
                f"Strong against {duel.TYPES[beats]} {beats.title()},"
                f" weak to " + ", ".join(f"{duel.TYPES[t]} {t.title()}" for t in weak_to)
                + f"\nMoves hit x{duel.strength(level):.2f} at this level.\n\n"
                + "\n".join(lines) + f"\n\n{growth}"
            ),
            colour=config.CARD_COLOUR,
        )
        embed.set_footer(text=row["series"])
        await ctx.send(embed=embed, **utils.art_on(embed, row["image_url"]))

    @commands.command(name="train", aliases=["levelup"])
    @commands.guild_only()
    async def train(self, ctx, *, character: str):
        """`$train <character>` — spend karuda on a duel level."""
        db = self.bot.db
        gid = ctx.guild.id
        row = self._owned(gid, ctx.author.id, character)
        if not row:
            await ctx.send(f"No `{character}` in your harem.")
            return
        level, _ = db.duel_level(gid, row["id"])
        cost = duel.level_cost(level)
        if cost is None:
            await ctx.send(f"**{row['name']}** is already level {duel.MAX_LEVEL}.")
            return
        if not db.buy_duel_level(gid, ctx.author.id, row["id"], level + 1, cost):
            await ctx.send(f"Lv{level + 1} for **{row['name']}** costs **{cost:,}** karuda.")
            return
        await ctx.send(f"⬆️ **{row['name']}** trained to Lv{level + 1} (-{cost:,} karuda)."
                       f" Their moves now hit x{duel.strength(level + 1):.2f}.")


def duel_embed(battle, dice: str, art, last: int = 4) -> discord.Embed:
    """The fight as it stands: both sides' active character, HP bars, who
    is left on each bench, and the last few moves."""
    a, b = battle.sides
    whose = ""
    if battle.winner is None:
        team = battle.current
        whose = (f"\n\n▶️ **{team.name}** — pick who to send out." if team.must_switch
                 else f"\n\n▶️ **{team.name}**'s turn — attack, or switch.")
    embed = discord.Embed(
        title=f"{a.name} vs {b.name}",
        description=dice + "\n\n" + "\n".join(battle.log[-last:]) + whose,
        colour=config.CLAIMED_COLOUR if battle.winner is not None else config.CARD_COLOUR,
    )
    for team in (a, b):
        f = team.fighter
        status = (" 🛡️" if f.guard else "") + (" 💪" if f.power > 1 else "")
        left = "".join("🟢" if m.hp > 0 else "⚫" for m in team.members)
        embed.add_field(
            name=f"{duel.TYPES[f.type]} {f.name} Lv{f.level}{status}",
            value=f"{team.name} {left}\n`{duel.hp_bar(f.hp, f.max_hp)}` {f.hp}/{f.max_hp} HP",
        )
    # Like the games it copies: the challenger big at the bottom, the other
    # side small in the corner.
    if art[0]:
        embed.set_image(url=art[0])
    if art[1]:
        embed.set_thumbnail(url=art[1])
    return embed


class TurnView(discord.ui.View):
    """One turn's controls: the active character's moves, a menu to switch,
    and Give up. Only the player on turn can use them. Moves that would be
    super effective are green, resisted ones grey, as a hint."""

    def __init__(self, battle, timeout: float = TURN_SECONDS):
        super().__init__(timeout=timeout)
        self.battle = battle
        self.choice = None
        team = battle.current
        me, foe = team.fighter, battle.other.fighter
        if not team.must_switch:
            for key in me.moves:
                move = duel.MOVES[key]
                ready = me.ready(key)
                times = duel.effectiveness(move.type, foe.type)
                style = (discord.ButtonStyle.success if times > 1
                         else discord.ButtonStyle.secondary if times < 1
                         else discord.ButtonStyle.primary)
                button = discord.ui.Button(
                    label=move.name if ready else f"{move.name} (resting)",
                    emoji=move.emoji, disabled=not ready, style=style, row=0,
                )
                button.callback = self._picked(("move", key))
                self.add_item(button)
        bench = team.bench()
        if bench:
            menu = discord.ui.Select(
                placeholder="Send out..." if team.must_switch else "Switch to...",
                options=[discord.SelectOption(
                    label=team.members[i].name[:100], value=str(i),
                    emoji=duel.TYPES[team.members[i].type],
                    description=(f"{team.members[i].type.title()} · Lv{team.members[i].level}"
                                 f" · {team.members[i].hp}/{team.members[i].max_hp} HP"),
                ) for i in bench],
                row=1,
            )
            menu.callback = self._switched(menu)
            self.add_item(menu)
        give_up = discord.ui.Button(label="Give up", style=discord.ButtonStyle.danger, row=2)
        give_up.callback = self._give_up
        self.add_item(give_up)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.battle.current.user_id:
            await interaction.response.send_message("It's not your turn.", ephemeral=True)
            return False
        return True

    def _picked(self, choice):
        async def callback(interaction: discord.Interaction):
            self.choice = choice
            await interaction.response.defer()
            self.stop()
        return callback

    def _switched(self, menu):
        async def callback(interaction: discord.Interaction):
            self.choice = ("switch", int(menu.values[0]))
            await interaction.response.defer()
            self.stop()
        return callback

    async def _give_up(self, interaction: discord.Interaction):
        self.battle.forfeit()
        await interaction.response.defer()
        self.stop()


async def setup(bot):
    await bot.add_cog(Games(bot))
