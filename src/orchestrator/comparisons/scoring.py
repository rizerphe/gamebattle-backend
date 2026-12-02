"""Two ratings per game, one from teachers and one from students, and how they combine.

A comparison is tagged with the role of whoever rated it. Each role has its own
Elo. Each Elo is turned into the probability that the game beats an average game
(one rated ``INITIAL_ELO``) in that role's eyes::

    p = 1 / (1 + 10 ** (-(elo - 1000) / 400))

The two probabilities are combined by their geometric mean, and that probability
is read back as an Elo against the same anchor::

    score = 1000 + 400 * log10(p / (1 - p))

So the leaderboard score is on the familiar Elo scale: 1000 is an average game,
and a game with 1150 among students and 900 among teachers gets
p = sqrt(0.70 * 0.36) = 0.50, a score of 1000. A game with only one Elo has that
Elo as its score; a game with neither has no score.

The teacher side is the part meant to be swapped: ``Comparisons`` asks a
``TeacherScores`` for teacher standings, so a list of teacher-provided scores can
replace the Elo computed from teacher comparisons without touching the rest.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from orchestrator.comparisons.pairing import INITIAL_ELO

Role = Literal["teacher", "student"]
ROLES: tuple[Role, ...] = ("teacher", "student")

SCALE = 400.0
# Keeps the logit finite if the probabilities underflow to 0 or round to 1.
_EPSILON = 1e-12


@dataclass(frozen=True)
class Standing:
    """One role's rating of a game. ``plays`` is 0 for scores that are not from comparisons."""

    elo: float
    plays: int = 0


@dataclass(frozen=True)
class GameStanding:
    """Both roles' ratings of a game. ``None`` means nobody of that role has rated it."""

    teacher: Standing | None = None
    student: Standing | None = None

    @property
    def plays(self) -> int:
        return sum(s.plays for s in (self.teacher, self.student) if s is not None)

    def of(self, role: Role) -> Standing | None:
        return self.teacher if role == "teacher" else self.student


Standings = dict[UUID, GameStanding]


class TeacherScores(Protocol):
    """Where teacher scores come from. Swap this to use something other than teacher Elo."""

    async def load(self) -> dict[UUID, Standing]: ...


def win_probability(elo: float) -> float:
    """Chance a game rated ``elo`` beats a game rated ``INITIAL_ELO``."""

    return 1 / (1 + 10 ** (-(elo - INITIAL_ELO) / SCALE))


def elo_from_probability(p: float) -> float:
    """Inverse of ``win_probability``: the Elo that beats an average game with chance ``p``."""

    p = min(max(p, _EPSILON), 1 - _EPSILON)
    return INITIAL_ELO + SCALE * math.log10(p / (1 - p))


def geometric_mean(teacher: float | None, student: float | None) -> float | None:
    """The geometric mean, where a missing value is ignored rather than counted as zero."""

    present = [value for value in (teacher, student) if value is not None]
    if not present:
        return None
    return math.prod(present) ** (1 / len(present))


def combined_scores(
    teacher: Mapping[UUID, Standing], student: Mapping[UUID, Standing]
) -> dict[UUID, float]:
    """Leaderboard score, as an Elo, for every game that has at least one Elo."""

    scores: dict[UUID, float] = {}
    for game in teacher.keys() | student.keys():
        teacher_standing = teacher.get(game)
        student_standing = student.get(game)
        p = geometric_mean(
            win_probability(teacher_standing.elo) if teacher_standing else None,
            win_probability(student_standing.elo) if student_standing else None,
        )
        if p is not None:
            scores[game] = elo_from_probability(p)
    return scores
