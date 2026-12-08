"""`$tuto` — the tutorial, built the way Mudae's is.

Steps hold substeps; substeps can be done in any order; a step is finished
only when all of them are, and finishing pays a reward. Progress comes from
actually using the commands rather than from pressing a button that says "I
have read this", which is the whole idea.

Each chapter is shown as a picture (tutocard.py) laid out like a game's
tutorial archive - the chapter list down the left, every challenge of the
chapter in a framed panel on the right - with buttons to page through it.
The commands still to try go in the message as text, since a picture can't
be copied from.

The listener is deliberately narrow: it only ever looks at the substeps of
the step you are currently on. Mudae works this way too, and it matters -
credit for work done before you reached a step would let somebody arrive at
step nine with it already finished and learn nothing.
"""
import asyncio
import io
import re
import string

import discord
from discord.ext import commands

import config
import tutocard
import tutorial

DONE = "✅"


class Tutorial(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        # The twenty main chapters became ten; move everyone's progress once.
        moved = self.bot.db.merge_tutorial_chapters(tutorial.MERGED_PAIRS)
        if moved:
            print(f"[tutorial] moved {moved} players onto the merged chapters")

    # ------------------------------------------------------------ progress

    def _state(self, ctx_or_guild, user_id):
        db = self.bot.db
        gid = getattr(ctx_or_guild, "id", ctx_or_guild)
        return db, gid, db.tuto_step(gid, user_id)

    async def _grant(self, channel, guild_id: int, user_id: int, reward: dict):
        """Pay for a finished step."""
        db = self.bot.db
        if reward.get("karuda"):
            db.add_karuda(guild_id, user_id, reward["karuda"])
        if reward.get("item"):
            db.add_item(guild_id, user_id, reward["item"], 1)
        if reward.get("keys"):
            db.add_keys(guild_id, user_id, reward["keys"])
        if reward.get("wish_slot"):
            player = db.get_player(guild_id, user_id)
            db.update_player(
                guild_id, user_id,
                extra_wish_slots=player["extra_wish_slots"] + reward["wish_slot"])
        if reward.get("rolls"):
            self.bot.cooldowns.grant_rolls(guild_id, user_id, reward["rolls"])

    async def _advance(self, channel, guild_id: int, user_id: int, step: int):
        """Finish a step if every substep is done, and pay for it."""
        db = self.bot.db
        entry = tutorial.step(step)
        wanted = {sub["key"] for sub in entry["substeps"]}
        done = db.finished_substeps(guild_id, user_id, step)
        if not wanted <= done:
            return False

        finished = step >= tutorial.TOTAL_STEPS
        db.set_tuto_step(guild_id, user_id, step if finished else step + 1)
        if step > tutorial.MAIN_STEPS and "_skipped" in done:
            earned = "No reward: a Pro tier with a skipped goal does not pay."
        # finish_substep is False if the marker is there: paid already.
        elif db.finish_substep(guild_id, user_id, step, "_paid"):
            await self._grant(channel, guild_id, user_id, entry["reward"])
            earned = f"You earned {tutorial.describe_reward(entry['reward'])}."
        elif finished:
            return False
        else:
            earned = "You were already paid for this one."

        embed = discord.Embed(
            title=f"\U0001f389  Step {step} complete — {entry['title']}",
            description=earned,
            colour=db.get_pref(guild_id, "cardcolour", config.CARD_COLOUR),
        )
        if finished:
            embed.add_field(
                name="That is all of it",
                value="Every chapter and every Pro tier. There is nothing left"
                      " for the tutorial to ask of you.",
                inline=False,
            )
        else:
            following = tutorial.step(step + 1)
            embed.add_field(
                name=f"Step {step + 1}",
                value=following["title"],
                inline=False,
            )
            embed.set_footer(text=f"{config.PREFIX}tuto for what is next")
        try:
            await channel.send(f"<@{user_id}>", embed=embed)
        except discord.HTTPException:
            pass
        return True

    async def credit(self, ctx, command_name: str):  # noqa: C901
        """Tick off any substep of the current step this command satisfies."""
        if ctx.guild is None:
            return
        db = self.bot.db
        gid = ctx.guild.id
        user = ctx.author.id
        step = db.tuto_step(gid, user)
        if step > tutorial.TOTAL_STEPS:
            return

        done = db.finished_substeps(gid, user, step)
        newly = []
        for sub in tutorial.substeps_for(step):
            if sub["key"] in done:
                continue
            if sub["commands"] and command_name not in sub["commands"]:
                continue
            # Some substeps care how the command was used, not just that it
            # was - "$help" and "$help wish" are different lessons.
            wants = sub.get("wants")
            if wants and not wants(ctx):
                continue
            # A substep with no command of its own rides on its check, and
            # gets looked at whenever anything else happens. "Claim a
            # character" is not a command you type, so nothing else would
            # ever notice it was done.
            check = sub.get("check")
            if check and not check(db, gid, user):
                continue
            if db.finish_substep(gid, user, step, sub["key"]):
                newly.append(sub)

        if newly and not db.tuto_silent(gid, user):
            remaining = len(tutorial.substeps_for(step)) - len(
                db.finished_substeps(gid, user, step))
            for sub in newly:
                tail = (f" · {remaining} left in step {step}" if remaining
                        else "")
                try:
                    await ctx.send(
                        f"{DONE} **Substep complete** — {sub['title'].title()}"
                        f"{tail}",
                        delete_after=25,
                    )
                except discord.HTTPException:
                    pass
        # Also without anything new: a step already complete (a failed payout,
        # or a substep since removed) would otherwise never move on. The last
        # step has nowhere to go, so it only pays when something is new.
        if newly or step < tutorial.TOTAL_STEPS:
            await self._advance(ctx.channel, gid, user, step)

    @commands.Cog.listener()
    async def on_command_completion(self, ctx):
        """Every successful command is a chance to tick something off."""
        if ctx.guild is None or ctx.command is None:
            return
        try:
            await self.credit(ctx, ctx.command.qualified_name)
        except Exception:  # noqa: BLE001 - the tutorial must never eat a command
            pass

    def _skippable(self, guild_id: int, user_id: int, step: int,
                   done: set) -> list:
        """Unfinished substeps this server makes impossible: the marked ones,
        any whose commands it has switched off, and totals its limits are
        too low for."""
        db = self.bot.db
        off = set(db.disabled_commands(guild_id))

        def stuck(sub):
            needed = sub["commands"] or sub.get("needs")
            blocked = sub.get("blocked")
            return bool(sub.get("skippable")
                        or (needed and needed <= off)
                        or (blocked and blocked(db, guild_id, user_id)))

        return [sub for sub in tutorial.substeps_for(step)
                if sub["key"] not in done and stuck(sub)]

    # ------------------------------------------------------------ commands

    def _page(self, guild_id: int, user_id: int, number: int, prefix: str):
        """(page for tutocard.render, copyable commands line) for one
        chapter as this player sees it."""
        db = self.bot.db
        entry = tutorial.step(number)
        done = db.finished_substeps(guild_id, user_id, number)
        current = db.tuto_step(guild_id, user_id)
        pro = number > tutorial.MAIN_STEPS

        def state(n):
            if n < current or (n == current and n == tutorial.TOTAL_STEPS
                               and _all_done(db, guild_id, user_id, n)):
                return "done"
            return "current" if n == current else "locked"

        chapters = [{"number": n, "title": tutorial.step(n)["title"], "state": state(n)}
                    for n in range(1, tutorial.TOTAL_STEPS + 1)]
        substeps = [{
            "title": string.capwords(sub["title"].lower()),
            "hint": (_commands(sub["text"], prefix) or [_plain(sub["text"], prefix)])[0],
            "done": sub["key"] in done,
        } for sub in entry["substeps"]]
        ticked = sum(s["done"] for s in substeps)
        locked = number > current
        if locked:
            status = f"Locked · finish chapter {current} first"
        elif number < current:
            status = "Finished"
        else:
            status = "Any order"
            if self._skippable(guild_id, user_id, number, done):
                status += f" · stuck? {prefix}skipsubstep"
        page = {
            "section": "pro" if pro else "main",
            "heading": "Tutorial  /  " + ("Pro Tiers" if pro else "Main Chapters"),
            "finished": sum(c["state"] == "done" for c in chapters),
            "total_chapters": tutorial.TOTAL_STEPS,
            "chapters": chapters,
            "selected": number,
            "title": f"Chapter {number}  ·  {entry['title']}",
            "substeps": substeps,
            "ticked": ticked,
            "total": len(substeps),
            "reward": _plain(tutorial.describe_reward(entry["reward"]), prefix),
            "locked": locked,
            "status": status,
        }
        # The picture can't be copied from, so the commands still to try go
        # in the message as text.
        todo = [cmd for sub in entry["substeps"] if sub["key"] not in done
                for cmd in _commands(sub["text"], prefix)[:1]]
        line = ("Try: " + " · ".join(f"`{c}`" for c in todo)) if todo and not locked else ""
        return page, line

    async def _send_page(self, ctx_or_message, guild_id, user_id, number, prefix,
                         view=None, edit=False):
        page, line = self._page(guild_id, user_id, number, prefix)
        data = await asyncio.to_thread(tutocard.render, page)
        file = discord.File(io.BytesIO(data), filename="tutorial.png")
        if edit:
            await ctx_or_message.edit(content=line or None, attachments=[file], view=view)
            return ctx_or_message
        return await ctx_or_message.send(content=line or None, file=file, view=view)

    @commands.command(name="tuto", aliases=["do", "tutorial", "howto"])
    @commands.guild_only()
    async def tuto(self, ctx, number: int = None):
        """The tutorial. `$tuto 3` opens chapter 3."""
        db = self.bot.db
        if number is None:
            # Claiming is a button, not a command, so look for it before
            # drawing the page rather than showing it unticked.
            await self.credit(ctx, "")
        current = db.tuto_step(ctx.guild.id, ctx.author.id)
        if number is None:
            number = min(current, tutorial.TOTAL_STEPS)
        elif not 1 <= number <= tutorial.TOTAL_STEPS:
            await ctx.send(
                f"There are {tutorial.TOTAL_STEPS} chapters."
                f" `{ctx.prefix}tuto 1` is the first."
            )
            return
        prefix = ctx.prefix or config.PREFIX
        view = TutoView(self, ctx.guild.id, ctx.author.id, number, prefix)
        view.message = await self._send_page(ctx, ctx.guild.id, ctx.author.id,
                                             number, prefix, view=view)
    @commands.command(name="tutoprogress", aliases=["tutostatus"])
    @commands.guild_only()
    async def tutoprogress(self, ctx, member: discord.Member = None):
        """How far through the tutorial somebody is."""
        member = member or ctx.author
        db = self.bot.db
        gid = ctx.guild.id
        step = db.tuto_step(gid, member.id)
        done = sum(
            sub["key"] in db.finished_substeps(gid, member.id, number)
            for number in range(1, tutorial.TOTAL_STEPS + 1)
            for sub in tutorial.substeps_for(number))
        finished = step >= tutorial.TOTAL_STEPS and not (
            set(s["key"] for s in tutorial.substeps_for(tutorial.TOTAL_STEPS))
            - db.finished_substeps(gid, member.id, tutorial.TOTAL_STEPS))

        embed = discord.Embed(
            title=f"\U0001f4d8  {member.display_name}'s tutorial",
            description=(
                "Finished, every step." if finished else
                f"On step **{step}** of {tutorial.TOTAL_STEPS} —"
                f" *{tutorial.step(step)['title']}*"
            ),
            colour=db.get_pref(gid, "cardcolour", config.CARD_COLOUR),
        )
        embed.add_field(
            name="Substeps",
            value=f"**{done}** of {tutorial.TOTAL_SUBSTEPS} done",
            inline=True,
        )
        embed.add_field(
            name="Main steps",
            value=f"{min(step, tutorial.MAIN_STEPS)} of {tutorial.MAIN_STEPS}"
                  + ("\n*now in the Pro tiers*"
                     if step > tutorial.MAIN_STEPS else ""),
            inline=True,
        )
        await ctx.send(embed=embed)

    @commands.command(name="skipsubstep")
    @commands.guild_only()
    async def skipsubstep(self, ctx):
        """Skip a substep this server makes impossible.

        Only ones this server blocks (see _skippable). A Pro tier with a
        skipped goal pays nothing.
        """
        db = self.bot.db
        gid = ctx.guild.id
        user = ctx.author.id
        step = db.tuto_step(gid, user)
        done = db.finished_substeps(gid, user, step)
        blocked = self._skippable(gid, user, step, done)
        if not blocked:
            await ctx.send(
                "Nothing on this step can be skipped — every one of them is"
                " something you can do here."
            )
            return
        sub = blocked[0]
        db.finish_substep(gid, user, step, sub["key"])
        db.finish_substep(gid, user, step, "_skipped")
        await ctx.send(f"Skipped **{sub['title'].title()}**.")
        await self._advance(ctx.channel, gid, user, step)

    @commands.command(name="silentstep")
    @commands.guild_only()
    async def silentstep(self, ctx):
        """Stop the bot announcing each finished substep."""
        db = self.bot.db
        quiet = not db.tuto_silent(ctx.guild.id, ctx.author.id)
        db.set_tuto_silent(ctx.guild.id, ctx.author.id, quiet)
        await ctx.send(
            "Substep messages are **off**. Steps still announce themselves."
            if quiet else "Substep messages are **on** again."
        )

    @commands.command(name="skiptuto")
    @commands.guild_only()
    async def skiptuto(self, ctx):
        """Jump to the Pro tiers, if you finished the tutorial elsewhere."""
        db = self.bot.db
        gid = ctx.guild.id
        user = ctx.author.id
        if db.tuto_step(gid, user) > tutorial.MAIN_STEPS:
            await ctx.send("You are already past the main tutorial here.")
            return
        if not db.tuto_finished_anywhere(user, tutorial.MAIN_STEPS):
            await ctx.send(
                "This is for people who have finished the tutorial on another"
                " server. You have not yet — so there is nothing to skip."
            )
            return

        # No reward and no _paid marker: nothing was earned on this server.
        for number in range(db.tuto_step(gid, user), tutorial.MAIN_STEPS + 1):
            for sub in tutorial.substeps_for(number):
                db.finish_substep(gid, user, number, sub["key"])
        db.set_tuto_step(gid, user, tutorial.MAIN_STEPS + 1)
        await ctx.send(
            "Skipped to the Pro tiers. Skipped chapters don't pay a reward."
        )

    @commands.command(name="resettuto", aliases=["tutoreset"])
    @commands.guild_only()
    async def resettuto(self, ctx):
        """Start the tutorial again from step one. Rewards are not taken back."""
        gone = self.bot.db.reset_tutorial(ctx.guild.id, ctx.author.id)
        await ctx.send(
            f"Cleared **{gone}** substeps — back to step 1."
            f" Anything you were paid stays yours."
        )


def _all_done(db, guild_id: int, user_id: int, number: int) -> bool:
    wanted = {sub["key"] for sub in tutorial.substeps_for(number)}
    return wanted <= db.finished_substeps(guild_id, user_id, number)


def _plain(text: str, prefix: str) -> str:
    """Substep text for the picture: prefix filled in, markdown taken out."""
    return text.replace("{p}", prefix).replace("`", "").replace("**", "").replace("\n", " ")


def _commands(text: str, prefix: str) -> list:
    """The commands a substep's text names, ready to copy."""
    return re.findall(r"`([^`]+)`", text.replace("{p}", prefix))


class TutoView(discord.ui.View):
    """Buttons under a tutorial page: back, the chapter you're on, next,
    a jump between main chapters and Pro tiers, and a chapter menu. Only
    the person who opened it can use them."""

    def __init__(self, cog, guild_id: int, user_id: int, number: int, prefix: str):
        super().__init__(timeout=300)
        self.cog, self.guild_id, self.user_id = cog, guild_id, user_id
        self.number, self.prefix = number, prefix
        self.message = None
        self._build()

    def _build(self):
        self.clear_items()
        total = tutorial.TOTAL_STEPS
        current = min(self.cog.bot.db.tuto_step(self.guild_id, self.user_id), total)
        pro = self.number > tutorial.MAIN_STEPS

        def button(label, emoji, target, style=discord.ButtonStyle.secondary,
                   disabled=False):
            b = discord.ui.Button(label=label, emoji=emoji, style=style,
                                  disabled=disabled, row=0)
            b.callback = self._go(target)
            self.add_item(b)

        button("Back", "◀️", self.number - 1, disabled=self.number <= 1)
        button(f"Current ({current})", "\U0001f4cd", current,
               style=discord.ButtonStyle.success, disabled=self.number == current)
        button("Next", "▶️", self.number + 1, disabled=self.number >= total)
        if pro:
            button("Main chapters", "\U0001f4d8", min(current, tutorial.MAIN_STEPS))
        else:
            button("Pro tiers", "✨", tutorial.MAIN_STEPS + 1)

        start = max(1, min(self.number - 12, total - 24))
        options = []
        for n in range(start, min(total, start + 24) + 1):
            mark = "✅" if n < current else "\U0001f4cd" if n == current else "\U0001f512"
            options.append(discord.SelectOption(
                label=f"{n}. {tutorial.step(n)['title']}"[:100], value=str(n),
                emoji=mark, default=n == self.number))
        menu = discord.ui.Select(placeholder="Jump to a chapter", options=options, row=1)
        menu.callback = self._picked(menu)
        self.add_item(menu)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                f"This is someone else's tutorial. `{self.prefix}tuto` opens yours.",
                ephemeral=True)
            return False
        return True

    async def _show(self, interaction: discord.Interaction, number: int):
        self.number = max(1, min(number, tutorial.TOTAL_STEPS))
        self._build()
        await interaction.response.defer()
        await self.cog._send_page(interaction.message, self.guild_id, self.user_id,
                                  self.number, self.prefix, view=self, edit=True)

    def _go(self, number: int):
        async def callback(interaction: discord.Interaction):
            await self._show(interaction, number)
        return callback

    def _picked(self, menu):
        async def callback(interaction: discord.Interaction):
            await self._show(interaction, int(menu.values[0]))
        return callback

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


async def setup(bot):
    await bot.add_cog(Tutorial(bot))
