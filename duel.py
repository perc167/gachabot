"""The rules of a turn-based duel, kept apart from Discord.

$duel used to pick a winner in one dice throw weighted by value. A server
asked for a fight you can play: two characters, HP bars, a dice roll for who
goes first, then turns of picking a move until somebody drops. Everything
here is plain Python with the dice passed in, so the smoke test can play a
whole fight without a Discord connection.

Balance, as agreed with the owner:
  * 100 HP, plus up to 20 more for the most valuable characters - value
    helps, but moves and dice decide it.
  * Strike and Guard are free. The rest are bought with karuda and each
    climbs to level 5, +15% strength a level.
  * Heal and Critical rest a turn after use.
"""
import random
from dataclasses import dataclass, field

BASE_HP = 100
VALUE_HP = 20         # the most a character's value adds
VALUE_FULL = 1300     # utils.VALUE_CEILING: worth this much, get all of it
LOADOUT = 4           # moves taken into one fight
MAX_LEVEL = 5
# Karuda to reach level 2, 3, 4 and 5.
UPGRADE_COSTS = (500, 1000, 2000, 4000)
LEVEL_STEP = 0.15
SPREAD = 0.10         # damage and healing wobble this much either way
MISSES_TO_FORFEIT = 2  # turns in a row left unplayed


@dataclass(frozen=True)
class Move:
    key: str
    name: str
    emoji: str
    price: int        # 0 = everybody has it
    cooldown: int     # own turns it rests after use
    what: str         # one line for $abilities


MOVES = {m.key: m for m in (
    Move("strike", "Strike", "⚔️", 0, 0, "18 damage"),
    Move("guard", "Guard", "\U0001f6e1️", 0, 0, "halve the next hit you take"),
    Move("heal", "Heal", "\U0001f49a", 800, 1, "heal 25 HP, then rest a turn"),
    Move("powerup", "Power Up", "\U0001f525", 1200, 0, "your next hit does 1.5x"),
    Move("drain", "Drain", "\U0001f9db", 2000, 0, "15 damage, and heal that much"),
    Move("critical", "Critical", "\U0001f4a5", 3500, 1,
         "40% chance of 45 damage, then rest a turn"),
)}
STARTERS = tuple(k for k, m in MOVES.items() if not m.price)


def find_move(text: str):
    """A move from what somebody typed: its key, its name, or the start."""
    text = "".join((text or "").lower().split())
    for move in MOVES.values():
        if text in (move.key, move.name.lower().replace(" ", "")):
            return move
    starts = [m for m in MOVES.values() if text and m.key.startswith(text)]
    return starts[0] if len(starts) == 1 else None


def upgrade_cost(level: int):
    """Karuda from `level` to the next one, or None at the top."""
    return UPGRADE_COSTS[level - 1] if level < MAX_LEVEL else None


def strength(level: int) -> float:
    return 1 + LEVEL_STEP * (level - 1)


def max_hp(value: int) -> int:
    return BASE_HP + round(VALUE_HP * min(max(value, 0), VALUE_FULL) / VALUE_FULL)


def hp_bar(hp: int, top: int, width: int = 10) -> str:
    filled = round(width * hp / top) if top else 0
    if hp > 0:
        filled = max(1, filled)
    return "▰" * filled + "▱" * (width - filled)


@dataclass
class Fighter:
    user_id: int
    name: str              # the player's display name
    character: dict        # id, name, image_url
    max_hp: int
    moves: dict            # move key -> level, in button order
    hp: int = 0
    guard: float = 0.0     # share of the next hit taken that is blocked
    power: float = 1.0     # multiplier on the next hit dealt
    rest: dict = field(default_factory=dict)  # move key -> own turns left
    missed: int = 0        # turns in a row nobody played

    def __post_init__(self):
        self.hp = self.hp or self.max_hp

    def ready(self, key: str) -> bool:
        return not self.rest.get(key)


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
    def __init__(self, a: Fighter, b: Fighter, first: int, rng=random):
        self.sides = [a, b]
        self.turn = first
        self.rng = rng
        self.winner = None   # index of the side that won
        self.log = []

    @property
    def current(self) -> Fighter:
        return self.sides[self.turn]

    @property
    def other(self) -> Fighter:
        return self.sides[1 - self.turn]

    def _amount(self, base: float, level: int) -> float:
        return base * strength(level) * self.rng.uniform(1 - SPREAD, 1 + SPREAD)

    def _hit(self, base: float, level: int) -> int:
        """Damage from the side on turn to the other, through Guard and
        Power Up, both spent by it."""
        me, foe = self.current, self.other
        damage = self._amount(base, level) * me.power * (1 - foe.guard)
        me.power, foe.guard = 1.0, 0.0
        damage = min(foe.hp, max(1, round(damage)))
        foe.hp -= damage
        return damage

    def _heal(self, amount: int) -> int:
        me = self.current
        healed = min(me.max_hp - me.hp, amount)
        me.hp += healed
        return healed

    def use(self, key: str) -> str:
        """Play a move for the side on turn. Returns what happened."""
        me, foe = self.current, self.other
        level = me.moves[key]
        if not me.ready(key):
            raise ValueError(f"{key} is resting")
        who = f"**{me.character['name']}**"
        if key == "strike":
            line = f"{who} strikes for **{self._hit(18, level)}**."
        elif key == "guard":
            me.guard = min(0.8, 0.5 * strength(level))
            line = f"{who} guards: the next hit is cut by {me.guard:.0%}."
        elif key == "heal":
            line = f"{who} heals **{self._heal(round(self._amount(25, level)))}** HP."
        elif key == "powerup":
            me.power = max(me.power, 1 + 0.5 * strength(level))
            line = f"{who} powers up: next hit x{me.power:.2f}."
        elif key == "drain":
            dealt = self._hit(15, level)
            line = f"{who} drains **{dealt}** and heals **{self._heal(dealt)}**."
        elif key == "critical":
            if self.rng.random() < 0.4:
                line = f"{who} lands a **critical** for **{self._hit(45, level)}**!"
            else:
                line = f"{who} goes for a critical... and misses."
        else:
            raise ValueError(f"unknown move {key}")
        me.missed = 0
        return self._end_turn(key, line)

    def skip(self) -> str:
        """Nobody picked a move in time. Twice in a row loses the fight."""
        me = self.current
        me.missed += 1
        if me.missed >= MISSES_TO_FORFEIT:
            return self.forfeit()
        return self._end_turn(None, f"{me.name} let the turn go by.")

    def forfeit(self) -> str:
        self.winner = 1 - self.turn
        line = f"{self.current.name} gives up."
        self.log.append(line)
        return line

    def _end_turn(self, key, line: str) -> str:
        me = self.current
        me.rest = {k: n - 1 for k, n in me.rest.items() if n > 1}
        if key and MOVES[key].cooldown:
            me.rest[key] = MOVES[key].cooldown
        if self.other.hp <= 0:
            self.winner = self.turn
            line += f" **{self.other.character['name']}** is knocked out!"
        else:
            self.turn = 1 - self.turn
        self.log.append(line)
        return line
