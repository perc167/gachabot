"""Minigames.

Three of them, each doing a different job. The quiz is a faucet that rewards
knowing the roster; slots are a sink with a house edge; duels move karuda
between players without creating any, and learning duel moves is a sink.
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

    def _fighter(self, gid: int, member, name: str = None):
        """(Fighter, error) for whoever `member` sends in: the character they
        name, else their showcase, else their most valuable."""
        db = self.bot.db
        if name:
            character = db.find_character_by_name(name)
            if not character:
                return None, f"No character matching `{name}`."
            if db.owner_of(gid, character["id"]) != member.id:
                return None, f"**{character['name']}** is not owned by {member.display_name}."
        else:
            character = db.showcase_of(gid, member.id)
            if not character:
                owned = db.harem(gid, member.id, "karuda")
                if not owned:
                    return None, f"{member.display_name} has no characters to fight with."
                character = owned[0]
        value = utils.value_with_keys(db, gid, character,
                                      db.get_setting(gid, "karuda_rate"))
        known = db.duel_moves(gid, member.id, duel.STARTERS)
        moves = {k: known[k][0] for k in duel.MOVES if k in known and known[k][1]}
        return duel.Fighter(
            user_id=member.id, name=member.display_name,
            character={"id": character["id"], "name": character["name"],
                       "image_url": character["image_url"]},
            max_hp=duel.max_hp(value),
            moves=moves or {k: 1 for k in duel.STARTERS},
        ), None

    @commands.command(name="duel", aliases=["fight", "pokeduel"])
    @commands.guild_only()
    async def duel(self, ctx, member: discord.Member,
                   bet: typing.Optional[int] = 0, *, character: str = None):
        """`$duel @someone [bet] [character]` — a turn-based fight."""
        db = self.bot.db
        gid = ctx.guild.id
        if member.bot or member.id == ctx.author.id:
            await ctx.send("Pick a different person.")
            return
        if bet < 0:
            await ctx.send("The bet can't be below 0.")
            return
        busy = {ctx.author.id, member.id} & self.dueling
        if busy:
            await ctx.send(f"<@{busy.pop()}> is already in a duel.")
            return

        mine, error = self._fighter(gid, ctx.author, character)
        theirs, error = (None, error) if error else self._fighter(gid, member)
        if error:
            await ctx.send(error)
            return
        if bet:
            for who in (ctx.author, member):
                if db.get_player(gid, who.id)["karuda"] < bet:
                    await ctx.send(f"{who.display_name} cannot cover {bet:,}.")
                    return

        stakes = f" for **{bet:,}** karuda" if bet else ""
        view = Confirm({member.id})
        view.message = await ctx.send(
            f"{member.mention} — {ctx.author.display_name} challenges you to a"
            f" duel{stakes}.\n**{mine.character['name']}** ({mine.max_hp} HP) vs"
            f" **{theirs.character['name']}** ({theirs.max_hp} HP)",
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

        files, art = [], []
        for side in (a, b):
            url = side.character["image_url"]
            if url:
                await utils.have_art(url)
                file = utils.art_file(url)
                if file and file.filename not in {f.filename for f in files}:
                    files.append(file)
            art.append(utils.art_reference(url) if url else None)

        view = TurnView(battle)
        message = await ctx.send(embed=duel_embed(battle, dice, art),
                                 view=view, files=files)
        while True:
            await view.wait()
            if battle.winner is None:  # None here unless they gave up
                if view.choice:
                    battle.use(view.choice)
                else:
                    battle.skip()
            if battle.winner is not None:
                break
            view = TurnView(battle)
            await message.edit(embed=duel_embed(battle, dice, art), view=view)

        winner, loser = battle.sides[battle.winner], battle.sides[1 - battle.winner]
        result = (f"🏆 **{winner.character['name']}** wins it for"
                  f" <@{winner.user_id}>!")
        if bet:
            # shortcut: the loser pays what they still hold at the end; their
            # balance is not held during the fight, so spending it mid-duel
            # shrinks the prize. Escrow it if that gets abused.
            paid = min(bet, db.get_player(gid, loser.user_id)["karuda"])
            db.add_karuda(gid, loser.user_id, -paid)
            db.add_karuda(gid, winner.user_id, paid)
            result += f" They take **{paid:,}** karuda from <@{loser.user_id}>."
        battle.log.append(result)
        await message.edit(embed=duel_embed(battle, dice, art), view=None)
        ctx.did = True  # for the tutorial

    @commands.command(name="abilities", aliases=["moves"])
    @commands.guild_only()
    async def abilities(self, ctx):
        """Your duel moves, what they cost and what the next level costs."""
        db = self.bot.db
        gid = ctx.guild.id
        known = db.duel_moves(gid, ctx.author.id, duel.STARTERS)
        p = ctx.clean_prefix
        lines = []
        for key, move in duel.MOVES.items():
            if key in known:
                level, equipped = known[key]
                cost = duel.upgrade_cost(level)
                tail = f"next level {cost:,}" if cost else "max level"
                mark = "✅" if equipped else "▫️"
                lines.append(f"{mark} {move.emoji} **{move.name}** Lv{level} — {move.what}"
                             f" · {tail}")
            else:
                lines.append(f"🔒 {move.emoji} **{move.name}** — {move.what}"
                             f" · {move.price:,} karuda")
        embed = discord.Embed(
            title="Duel moves",
            description="\n".join(lines)
            + f"\n\n✅ = in your {duel.LOADOUT} for a fight."
              f" `{p}learn <move>` buys or levels one up, `{p}equip <move>` swaps it"
              f" in or out.",
            colour=config.CARD_COLOUR,
        )
        embed.set_footer(text=f"Balance {db.get_player(gid, ctx.author.id)['karuda']:,} karuda")
        await ctx.send(embed=embed)

    @commands.command(name="learn", aliases=["buymove"])
    @commands.guild_only()
    async def learn(self, ctx, *, move: str):
        """Buy a duel move, or level one you have up."""
        db = self.bot.db
        gid = ctx.guild.id
        found = duel.find_move(move)
        if not found:
            await ctx.send(f"No move called `{move}`. `{ctx.clean_prefix}abilities` lists them.")
            return
        known = db.duel_moves(gid, ctx.author.id, duel.STARTERS)
        if found.key in known:
            level = known[found.key][0]
            cost = duel.upgrade_cost(level)
            if cost is None:
                await ctx.send(f"**{found.name}** is already level {duel.MAX_LEVEL}.")
                return
            level, equip = level + 1, known[found.key][1]
        else:
            cost, level = found.price, 1
            equip = sum(e for _, e in known.values()) < duel.LOADOUT
        if not db.buy_duel_move(gid, ctx.author.id, found.key, level, cost, equip):
            await ctx.send(f"**{found.name}** Lv{level} costs **{cost:,}** karuda.")
            return
        note = "" if equip or level > 1 else (
            f" Your {duel.LOADOUT} slots are full: `{ctx.clean_prefix}equip` to swap it in.")
        await ctx.send(f"{found.emoji} **{found.name}** is now level {level}"
                       f" (-{cost:,} karuda).{note}")

    @commands.command(name="equip")
    @commands.guild_only()
    async def equip(self, ctx, *, move: str):
        """Take a duel move into fights, or leave it out."""
        db = self.bot.db
        gid = ctx.guild.id
        found = duel.find_move(move)
        known = db.duel_moves(gid, ctx.author.id, duel.STARTERS)
        if not found or found.key not in known:
            await ctx.send(f"You don't know `{move}`. `{ctx.clean_prefix}abilities` lists yours.")
            return
        count = sum(e for _, e in known.values())
        if known[found.key][1]:
            if count <= 1:
                await ctx.send("Keep at least one move.")
                return
            db.equip_duel_move(gid, ctx.author.id, found.key, False)
            await ctx.send(f"**{found.name}** is out ({count - 1}/{duel.LOADOUT}).")
        elif count >= duel.LOADOUT:
            await ctx.send(f"All {duel.LOADOUT} slots are full. Equip one of them to take it out first.")
        else:
            db.equip_duel_move(gid, ctx.author.id, found.key, True)
            await ctx.send(f"**{found.name}** is in ({count + 1}/{duel.LOADOUT}).")


def duel_embed(battle, dice: str, art) -> discord.Embed:
    """The fight as it stands: dice, both HP bars, the last few moves."""
    a, b = battle.sides
    if battle.winner is None:
        whose = f"\n\n▶️ **{battle.current.name}**'s turn — pick a move."
    else:
        whose = ""
    embed = discord.Embed(
        title=f"{a.character['name']} vs {b.character['name']}",
        description=dice + "\n\n" + "\n".join(battle.log[-4:]) + whose,
        colour=config.CLAIMED_COLOUR if battle.winner is not None else config.CARD_COLOUR,
    )
    for side in (a, b):
        status = ""
        if side.guard:
            status += " 🛡️"
        if side.power > 1:
            status += " 🔥"
        embed.add_field(
            name=f"{side.character['name']}{status}",
            value=f"{side.name}\n`{duel.hp_bar(side.hp, side.max_hp)}` {side.hp}/{side.max_hp} HP",
        )
    # Like the games it copies: the challenger big at the bottom, the other
    # side small in the corner.
    if art[0]:
        embed.set_image(url=art[0])
    if art[1]:
        embed.set_thumbnail(url=art[1])
    return embed


class TurnView(discord.ui.View):
    """One turn's buttons. Only the player on turn can press them."""

    def __init__(self, battle, timeout: float = TURN_SECONDS):
        super().__init__(timeout=timeout)
        self.battle = battle
        self.choice = None
        me = battle.current
        for key, level in me.moves.items():
            move = duel.MOVES[key]
            ready = me.ready(key)
            button = discord.ui.Button(
                label=f"{move.name} Lv{level}" if ready else f"{move.name} (resting)",
                emoji=move.emoji, disabled=not ready,
                style=discord.ButtonStyle.primary,
            )
            button.callback = self._picked(key)
            self.add_item(button)
        give_up = discord.ui.Button(label="Give up", style=discord.ButtonStyle.danger)
        give_up.callback = self._give_up
        self.add_item(give_up)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.battle.current.user_id:
            await interaction.response.send_message("It's not your turn.", ephemeral=True)
            return False
        return True

    def _picked(self, key):
        async def callback(interaction: discord.Interaction):
            self.choice = key
            await interaction.response.defer()
            self.stop()
        return callback

    async def _give_up(self, interaction: discord.Interaction):
        self.battle.forfeit()
        await interaction.response.defer()
        self.stop()


async def setup(bot):
    await bot.add_cog(Games(bot))
