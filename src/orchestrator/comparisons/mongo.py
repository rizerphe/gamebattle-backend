"""Comparisons and Elo in MongoDB.

A comparison document keeps the two session lists, the rating once it is
accepted, and the sessions already observed to have exited on their own. Elo
for a game is one document in ``ratings`` holding one entry per role (teacher,
student), created by that role's first counted vote.
"""

from typing import Any
from uuid import UUID

from pymongo import ASCENDING, DESCENDING
from pymongo.asynchronous.database import AsyncDatabase

from orchestrator.comparisons.models import Comparison
from orchestrator.comparisons.scoring import ROLES, GameStanding, Role, Standing, Standings
from orchestrator.sessions.mongo import MongoSessions


async def create_indexes(db: AsyncDatabase) -> None:
    await db.comparisons.create_index([("player", ASCENDING), ("rating", ASCENDING)])
    await db.comparisons.create_index([("started_at", DESCENDING)])


class MongoComparisons:
    def __init__(self, db: AsyncDatabase):
        self._comparisons = db.comparisons
        self._sessions = MongoSessions(db)

    async def add(self, comparison: Comparison) -> None:
        await self._comparisons.insert_one(_dump(comparison))

    async def get(self, comparison_id: UUID) -> Comparison | None:
        found = await self._comparisons.find_one({"_id": comparison_id})
        return _load(found) if found else None

    async def list_all(self) -> list[Comparison]:
        docs = await self._comparisons.find({}).sort("started_at", DESCENDING).to_list()
        return [_load(document) for document in docs]

    async def open_for(self, player: UUID) -> Comparison | None:
        found = await self._comparisons.find_one(
            {"player": player, "rating": None, "abandoned": {"$ne": True}}
        )
        return _load(found) if found else None

    async def abandon_open(self) -> None:
        await self._comparisons.update_many(
            {"rating": None, "abandoned": {"$ne": True}}, {"$set": {"abandoned": True}}
        )

    async def rated_by(self, player: UUID) -> int:
        """How many comparisons this player has rated."""

        return await self._comparisons.count_documents(
            {"player": player, "rating": {"$ne": None}}
        )

    async def assigned_games(self, player: UUID) -> set[UUID]:
        """Games this player has already been given, in any comparison."""

        docs = await self._comparisons.find({"player": player}, {"sessions": 1}).to_list()
        session_ids = [session_id for doc in docs for side in doc["sessions"] for session_id in side]
        if not session_ids:
            return set()
        sessions = await self._sessions.get_many(session_ids)
        return {session.game for session in sessions.values()}

    async def append(self, comparison_id: UUID, side: int, session_id: UUID) -> Comparison:
        await self._comparisons.update_one(
            {"_id": comparison_id}, {"$push": {f"sessions.{side}": session_id}}
        )
        found = await self.get(comparison_id)
        if found is None:
            raise KeyError(comparison_id)
        return found

    async def remember_exits(self, comparison_id: UUID, session_ids: list[UUID]) -> Comparison:
        if session_ids:
            await self._comparisons.update_one(
                {"_id": comparison_id}, {"$addToSet": {"exited": {"$each": session_ids}}}
            )
        found = await self.get(comparison_id)
        if found is None:
            raise KeyError(comparison_id)
        return found

    async def record_rating(
        self,
        comparison_id: UUID,
        score: float,
        rated_at: float,
        confirmed_warning: bool,
        voter_role: Role,
    ) -> bool:
        """Store the rating if it is still unset. False when another request won."""

        result = await self._comparisons.update_one(
            {"_id": comparison_id, "rating": None},
            {
                "$set": {
                    "rating": score,
                    "rated_at": rated_at,
                    "confirmed_warning": confirmed_warning,
                    "voter_role": voter_role,
                }
            },
        )
        return result.modified_count == 1

    async def list_rated(self) -> list[Comparison]:
        """Rated comparisons, oldest rating first."""

        docs = (
            await self._comparisons.find({"rating": {"$ne": None}})
            .sort("rated_at", ASCENDING)
            .to_list()
        )
        return [_load(document) for document in docs]


class MongoRatings:
    def __init__(self, db: AsyncDatabase):
        self._ratings = db.ratings
        self._players = db.players

    async def get(self, game_id: UUID) -> GameStanding:
        found = await self._ratings.find_one({"_id": game_id})
        return _standing(found) if found else GameStanding()

    async def all(self) -> Standings:
        rows = await self._ratings.find({}).to_list()
        return {row["_id"]: _standing(row) for row in rows}

    async def replace(self, table: Standings) -> None:
        """Make ``table`` the ratings: replace every row, then drop the rest."""

        for game_id, standing in table.items():
            document: dict[str, Any] = {"_id": game_id}
            for role in ROLES:
                entry = standing.of(role)
                if entry is not None:
                    document[role] = {"elo": entry.elo, "plays": entry.plays}
            await self._ratings.replace_one({"_id": game_id}, document, upsert=True)
        await self._ratings.delete_many({"_id": {"$nin": list(table)}})

    async def names(self, game_ids: list[UUID]) -> dict[UUID, str | None]:
        players = await self._players.find({"_id": {"$in": game_ids}}).to_list()
        return {
            document["_id"]: document.get("name")
            if isinstance(document.get("name"), str)
            else None
            for document in players
        }


class StoredTeacherScores:
    """Teacher standings from the Elo the comparisons produced. The default ``TeacherScores``."""

    def __init__(self, ratings: MongoRatings):
        self._ratings = ratings

    async def load(self) -> dict[UUID, Standing]:
        return {
            game: standing.teacher
            for game, standing in (await self._ratings.all()).items()
            if standing.teacher is not None
        }


def _standing(row: dict[str, Any]) -> GameStanding:
    """Rows written before roles existed have no role entries and count as unrated."""

    def entry(role: Role) -> Standing | None:
        value = row.get(role)
        if not isinstance(value, dict):
            return None
        return Standing(float(value["elo"]), int(value["plays"]))

    return GameStanding(teacher=entry("teacher"), student=entry("student"))


def _dump(comparison: Comparison) -> dict[str, Any]:
    return {
        "_id": comparison.id,
        "player": comparison.player,
        "sessions": [list(side) for side in comparison.sessions],
        "rating": comparison.rating,
        "exited": list(comparison.exited),
        "started_at": comparison.started_at,
        "abandoned": comparison.abandoned,
        "rated_at": comparison.rated_at,
        "confirmed_warning": comparison.confirmed_warning,
        "voter_role": comparison.voter_role,
    }


def _load(document: dict[str, Any]) -> Comparison:
    sides = document["sessions"]
    return Comparison(
        id=document["_id"],
        player=document["player"],
        sessions=(tuple(sides[0]), tuple(sides[1])),
        rating=document.get("rating"),
        exited=frozenset(document.get("exited", ())),
        started_at=float(document.get("started_at") or 0),
        abandoned=bool(document.get("abandoned", False)),
        rated_at=document["rated_at"],
        confirmed_warning=document["confirmed_warning"],
        voter_role="teacher" if document.get("voter_role") == "teacher" else "student",
    )
