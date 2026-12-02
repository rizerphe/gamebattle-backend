"""Players and their games.

Each player has one ``GameFiles`` history, stored in MongoDB. Launching a
snapshot is ``Sessions``' job; this only resolves players, games, and snapshots.
"""

from collections.abc import Collection
from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from pymongo.asynchronous.database import AsyncDatabase

from orchestrator.files.models import GameFiles, NoEntrypoint, Snapshot, entrypoint
from orchestrator.files.mongo import MongoGameFiles
from orchestrator.games.models import Game


class Missing(Exception):
    pass


@dataclass
class Player:
    id: UUID
    files: GameFiles


class Store:
    def __init__(self, db: AsyncDatabase):
        self.db = db

    def player(self, key: str) -> Player:
        player_id = uuid5(NAMESPACE_URL, f"gamebattle:{key}")
        return Player(id=player_id, files=MongoGameFiles(self.db, player_id))

    async def own_game(self, owner: str) -> Game:
        player = self.player(owner)
        document = await self.db.players.find_one({"_id": player.id})
        name = document.get("name") if document else None
        return Game(id=player.id, name=name if isinstance(name, str) else None)

    async def game(self, game_id: UUID) -> Game:
        """Anyone's game. Unlike ``own_game``, an id nobody has used is ``Missing``."""

        document = await self.db.players.find_one({"_id": game_id})
        if document is None and not await self.db.snapshots.find_one({"player": game_id}):
            raise Missing(game_id)
        name = document.get("name") if document else None
        return Game(id=game_id, name=name if isinstance(name, str) else None)

    async def list_games(self) -> list[Game]:
        """Games that have a stored name or a snapshot.

        ``GET /game`` alone does not create either, so a caller who has only
        been identified is absent. Names sort first, case-insensitively, then
        id; an unset name sorts last.
        """

        names: dict[UUID, str | None] = {}
        for document in await self.db.players.find().to_list():
            name = document.get("name")
            names[document["_id"]] = name if isinstance(name, str) else None
        for player_id in await self.db.snapshots.distinct("player"):
            names.setdefault(player_id, None)
        games = [Game(id=game_id, name=name) for game_id, name in names.items()]
        return sorted(
            games,
            key=lambda game: (game.name is None, (game.name or "").casefold(), game.id),
        )

    async def search_files(
        self, query: str, *, per_game: int = 20
    ) -> list[tuple[UUID, str | None, list[tuple[str, int, str]]]]:
        """Case-insensitive substring search in every game's latest saved files.

        Returns ``(game, name, [(path, line, text)])`` for each game with a
        match, named games first as in ``list_games``. Drafts are not searched.
        """

        needle = query.casefold()
        found: dict[UUID, list[tuple[str, int, str]]] = {}
        # One indexed lookup per game; sorting every snapshot would exceed Mongo's memory limit.
        for player_id in await self.db.snapshots.distinct("player"):
            document = await self.db.snapshots.find_one(
                {"player": player_id}, {"files": 1}, sort=[("number", -1)]
            )
            if document is None:
                continue
            matches: list[tuple[str, int, str]] = []
            for file in sorted(document["files"], key=lambda f: f["path"]):
                content = file.get("saved_content")
                if content is None:
                    continue
                text = bytes(content).decode("utf-8", errors="replace")
                if needle not in text.casefold():
                    continue
                for number, line in enumerate(text.splitlines(), start=1):
                    if needle in line.casefold():
                        matches.append((file["path"], number, line.strip()[:300]))
                if len(matches) >= per_game:
                    break
            if matches:
                found[player_id] = matches[:per_game]
        games = await self.list_games()
        return [(game.id, game.name, found[game.id]) for game in games if game.id in found]

    async def game_files(self, game_id: UUID) -> GameFiles:
        """Anyone's files. An id nobody has used is ``Missing``."""

        await self.game(game_id)
        return MongoGameFiles(self.db, game_id)

    async def revision(self, game_id: UUID, snapshot_id: UUID) -> Snapshot:
        """One snapshot of ``game_id``."""

        try:
            return await MongoGameFiles(self.db, game_id).get_snapshot(snapshot_id)
        except KeyError as error:
            raise Missing(snapshot_id) from error

    async def published(self, game_id: UUID) -> Snapshot:
        """The snapshot ``game_id`` currently publishes."""

        try:
            return await MongoGameFiles(self.db, game_id).get_snapshot("published")
        except KeyError as error:
            raise Missing(game_id) from error

    async def set_game_name(self, owner: str, name: str) -> Game:
        player = self.player(owner)
        await self.db.players.update_one(
            {"_id": player.id}, {"$set": {"name": name}}, upsert=True
        )
        return Game(id=player.id, name=name)

    async def published_game_ids(self, exclude: Collection[UUID] = ()) -> list[UUID]:
        """Games with a published snapshot, in id order, minus ``exclude``.

        One query. Whether the snapshot can run is ``runnable_snapshot``'s job.
        """

        documents = await self.db.players.find(
            {
                "_id": {"$nin": list(exclude)},
                "published": {"$exists": True, "$ne": None},
            },
            {"_id": 1},
        ).to_list()
        return sorted(document["_id"] for document in documents)

    async def runnable_snapshot(self, game_id: UUID) -> Snapshot | None:
        """The published snapshot, or None when it is gone or has no entrypoint."""

        try:
            snapshot = await self.published(game_id)
            entrypoint(snapshot)
        except (Missing, NoEntrypoint):
            return None
        return snapshot
