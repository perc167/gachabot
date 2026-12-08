"""The rules of a turn-based team duel, kept apart from Discord.

Duels are Paper's answer to "Mudae, but you can play it": each player brings
a team of 1-6 characters from their harem, sends one out, and the two sides
take turns attacking, guarding, healing or switching until one team has
nobody left standing.

What makes each character feel like theirs:
  * A type (Fire, Water, Nature, Thunder, Light, Shadow) and four moves,
    worked out from their name and series. The roster is 100,000 strong, so
    nobody could hand-write kits; hashing gives every character the same kit
    every time, in every server, without storing anything.
  * HP from rarity: the rarer (more valuable) the character, the more HP,
    from 80 up to 180.
  * A level, 1 to 25, earned with battle XP or bought with karuda. Every
    level makes all of that character's moves 4% stronger.

Types run in a wheel - Fire > Nature > Thunder > Water > Fire - with Light
and Shadow each strong against the other. Strong hits do 1.5x; hitting your
own type, or the type that beats you, does 0.75x.

Everything here is plain Python with the dice passed in, so the smoke test
can play a whole fight without a Discord connection.
"""
import random
import zlib
from dataclasses import dataclass, field

BASE_HP = 80
VALUE_HP = 100         # the most a character's value adds
VALUE_FULL = 1300      # utils.VALUE_CEILING: worth this much, get all of it
TEAM_MAX = 6
TEAM_DEFAULT = 3
MAX_LEVEL = 25
LEVEL_STEP = 0.04      # strength per level above 1
SPREAD = 0.10          # damage and healing wobble this much either way
MISSES_TO_FORFEIT = 2  # turns in a row left unplayed
SUPER, RESISTED = 1.5, 0.75

# Battle XP: everyone who was sent out gets some, winners more, plus a bonus
# for each knockout they landed.
XP_WIN, XP_LOSS, XP_KO = 40, 15, 10

TYPES = {
    "fire": "🔥", "water": "💧", "nature": "🌿",
    "thunder": "⚡", "light": "✨", "shadow": "🌑",
}
STRONG = {"fire": "nature", "nature": "thunder", "thunder": "water",
          "water": "fire", "light": "shadow", "shadow": "light"}


@dataclass(frozen=True)
class Move:
    key: str
    name: str
    emoji: str
    kind: str         # hit, guard, heal, power, drain, crit
    power: int        # damage or healing at level 1
    cooldown: int     # own turns it rests after use
    type: str = ""    # blank = no type, never super or resisted
    what: str = ""    # one line for $abilities


def _typed(kind_type: str, basic: str, big: str) -> tuple:
    emoji = TYPES[kind_type]
    return (
        Move(f"{kind_type}1", basic, emoji, "hit", 20, 0, kind_type,
             f"{kind_type.title()} hit, 20 damage"),
        Move(f"{kind_type}2", big, emoji, "hit", 34, 1, kind_type,
             f"big {kind_type.title()} hit, 34 damage, then rests a turn"),
    )


MOVES = {m.key: m for m in (
    *_typed("fire", "Ember", "Inferno"),
    *_typed("water", "Tidal Jab", "Tsunami"),
    *_typed("nature", "Vine Lash", "Bloom Burst"),
    *_typed("thunder", "Spark", "Thunderclap"),
    *_typed("light", "Radiance", "Judgement"),
    *_typed("shadow", "Shade Claw", "Eclipse"),
    Move("strike", "Strike", "⚔️", "hit", 18, 0, "", "18 damage, no type"),
    Move("guard", "Guard", "\U0001f6e1️", "guard", 50, 0, "",
         "halve the next hit taken"),
    Move("heal", "Heal", "\U0001f49a", "heal", 25, 1, "",
         "heal 25 HP, then rest a turn"),
    Move("powerup", "Power Up", "\U0001f4aa", "power", 50, 0, "",
         "the next hit does 1.5x"),
    Move("drain", "Drain", "\U0001f9db", "drain", 15, 0, "",
         "15 damage, and heal that much"),
    Move("critical", "Critical", "\U0001f4a5", "crit", 45, 1, "",
         "40% chance of 45 damage, then rest a turn"),
)}
EXTRAS = ("strike", "guard", "heal", "powerup", "drain", "critical")

# The old player-wide move shop, retired when duels became team fights.
# Kept only so the karuda people spent on it can be paid back.
RETIRED_PRICES = {"strike": 0, "guard": 0, "heal": 800, "powerup": 1200,
                  "drain": 2000, "critical": 3500}
RETIRED_UPGRADES = (500, 1000, 2000, 4000)


def retired_refund(move: str, level: int) -> int:
    return RETIRED_PRICES.get(move, 0) + sum(RETIRED_UPGRADES[:max(level, 1) - 1])


def kit(name: str, series: str) -> tuple:
    """(type, four move keys) for a character, the same every time. Every
    kit opens with its type's basic hit so nobody is left without damage."""
    rng = random.Random(zlib.crc32(f"{name}|{series}".encode("utf-8")))
    kind = rng.choice(list(TYPES))
    rest = rng.sample([f"{kind}2", *EXTRAS], 3)
    return kind, [f"{kind}1", *rest]


def effectiveness(move_type: str, target_type: str) -> float:
    if not move_type:
        return 1.0
    if STRONG[move_type] == target_type:
        return SUPER
    if move_type == target_type or STRONG[target_type] == move_type:
        return RESISTED
    return 1.0


def strength(level: int) -> float:
    return 1 + LEVEL_STEP * (level - 1)


def max_hp(value: int) -> int:
    return BASE_HP + round(VALUE_HP * min(max(value, 0), VALUE_FULL) / VALUE_FULL)


def xp_to_next(level: int) -> int:
    return 50 * level


def level_cost(level: int):
    """Karuda from `level` to the next one, or None at the top."""
    return 100 * level if level < MAX_LEVEL else None


def add_xp(level: int, xp: int, gain: int) -> tuple:
    """(level, xp) after earning `gain`. XP past the top level is dropped."""
    xp += gain
    while level < MAX_LEVEL and xp >= xp_to_next(level):
        xp -= xp_to_next(level)
        level += 1
    return level, (0 if level >= MAX_LEVEL else xp)


def hp_bar(hp: int, top: int, width: int = 10) -> str:
    filled = round(width * hp / top) if top else 0
    if hp > 0:
        filled = max(1, filled)
    return "▰" * filled + "▱" * (width - filled)


@dataclass
class Fighter:
    character: dict        # id, name, series, image_url
    type: str
    level: int
    max_hp: int
    moves: list            # move keys, in button order
    hp: int = 0
    guard: float = 0.0     # share of the next hit taken that is blocked
    power: float = 1.0     # multiplier on the next hit dealt
    rest: dict = field(default_factory=dict)  # move key -> own turns left
    fought: bool = False   # was sent out, so earns XP
    kos: int = 0

    def __post_init__(self):
        self.hp = self.hp or self.max_hp

    @property
    def name(self) -> str:
        return self.character["name"]

    def ready(self, key: str) -> bool:
        return not self.rest.get(key)


@dataclass
class Team:
    user_id: int
    name: str              # the player's display name
    members: list          # Fighters, lead first
    active: int = 0
    missed: int = 0        # turns in a row nobody played
    must_switch: bool = False  # the active one fainted; pick who's next

    def __post_init__(self):
        self.members[self.active].fought = True

    @property
    def fighter(self) -> Fighter:
        return self.members[self.active]

    def bench(self) -> list:
        """Indexes of teammates who could be sent out now."""
        return [i for i, f in enumerate(self.members)
                if f.hp > 0 and i != self.active]

    def standing(self) -> int:
        return sum(f.hp > 0 for f in self.members)


def roll_first(rng=random):
    """Each side throws a d6 until they differ. Returns every throw and the
    index (0 or 1) of the side that goes first."""
    throws = []
    while True:
        a, b = rng.randint(1, 6), rng.randint(1, 6)
        throws.append((a, b))
        if a != b:
            return throws, 0 if a > b else 1


class Battle:
    def __init__(self, a: Team, b: Team, first: int, rng=random):
        self.sides = [a, b]
        self.turn = first
        self.rng = rng
        self.winner = None   # index of the side that won
        self.log = []

    @property
    def current(self) -> Team:
        return self.sides[self.turn]

    @property
    def other(self) -> Team:
        return self.sides[1 - self.turn]

    def _amount(self, base: float, level: int) -> float:
        return base * strength(level) * self.rng.uniform(1 - SPREAD, 1 + SPREAD)

    def _hit(self, move: Move, base: float) -> tuple:
        """(damage, effectiveness) from the active fighter on turn to the
        other side's, through Guard and Power Up, both spent by it."""
        me, foe = self.current.fighter, self.other.fighter
        times = effectiveness(move.type, foe.type)
        damage = self._amount(base, me.level) * times * me.power * (1 - foe.guard)
        me.power, foe.guard = 1.0, 0.0
        damage = min(foe.hp, max(1, round(damage)))
        foe.hp -= damage
        return damage, times

    def _heal(self, amount: int) -> int:
        me = self.current.fighter
        healed = min(me.max_hp - me.hp, amount)
        me.hp += healed
        return healed

    @staticmethod
    def _effect(times: float) -> str:
        return (" It's super effective!" if times > 1
                else " It's not very effective..." if times < 1 else "")

    def use(self, key: str) -> str:
        """Play a move for the side on turn. Returns what happened."""
        team = self.current
        if team.must_switch:
            raise ValueError("pick who to send out first")
        me = team.fighter
        if key not in me.moves or not me.ready(key):
            raise ValueError(f"{key} can't be used now")
        move = MOVES[key]
        who = f"**{me.name}**"
        if move.kind == "hit":
            dealt, times = self._hit(move, move.power)
            line = f"{who} uses {move.name} for **{dealt}**.{self._effect(times)}"
        elif move.kind == "guard":
            me.guard = min(0.8, move.power / 100 * strength(me.level))
            line = f"{who} guards: the next hit is cut by {me.guard:.0%}."
        elif move.kind == "heal":
            line = f"{who} heals **{self._heal(round(self._amount(move.power, me.level)))}** HP."
        elif move.kind == "power":
            me.power = max(me.power, 1 + move.power / 100 * strength(me.level))
            line = f"{who} powers up: next hit x{me.power:.2f}."
        elif move.kind == "drain":
            dealt, _ = self._hit(move, move.power)
            line = f"{who} drains **{dealt}** and heals **{self._heal(dealt)}**."
        elif move.kind == "crit":
            if self.rng.random() < 0.4:
                dealt, _ = self._hit(move, move.power)
                line = f"{who} lands a **critical** for **{dealt}**!"
            else:
                line = f"{who} goes for a critical... and misses."
        else:
            raise ValueError(f"unknown move {key}")
        team.missed = 0
        return self._end_turn(key, line)

    def switch(self, index: int) -> str:
        """Send out another teammate. Free when the last one just fainted,
        otherwise it takes the turn, like the games."""
        team = self.current
        if index not in team.bench():
            raise ValueError("they can't be sent out")
        team.active = index
        team.fighter.fought = True
        line = f"{team.name} sends out **{team.fighter.name}**!"
        if team.must_switch:
            team.must_switch = False
            self.log.append(line)
            return line
        team.missed = 0
        return self._end_turn(None, line)

    def skip(self) -> str:
        """Nobody played in time. Twice in a row loses the fight."""
        team = self.current
        team.missed += 1
        if team.missed >= MISSES_TO_FORFEIT:
            return self.forfeit()
        if team.must_switch:
            self.switch(team.bench()[0])
        return self._end_turn(None, f"{team.name} let the turn go by.")

    def forfeit(self) -> str:
        self.winner = 1 - self.turn
        line = f"{self.current.name} gives up."
        self.log.append(line)
        return line

    def _end_turn(self, key, line: str) -> str:
        me, foe = self.current.fighter, self.other.fighter
        me.rest = {k: n - 1 for k, n in me.rest.items() if n > 1}
        if key and MOVES[key].cooldown:
            me.rest[key] = MOVES[key].cooldown
        if foe.hp <= 0 and not self.other.must_switch:
            me.kos += 1
            line += f" **{foe.name}** is knocked out!"
            if not self.other.bench():
                self.winner = self.turn
                self.log.append(line)
                return line
            self.other.must_switch = True
        self.turn = 1 - self.turn
        self.log.append(line)
        return line
