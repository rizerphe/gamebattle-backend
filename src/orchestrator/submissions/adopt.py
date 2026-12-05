"""Attach an imported game to its owner when they sign in after the import.

An import that finds no Firebase account stores the game under a placeholder
id derived from the roster address. When the student later signs in, their
real id differs, so their game and ratings would stay orphaned. This moves
everything from the placeholder id to the real one.
"""

import logging
from uuid import UUID

from orchestrator.store import Store
from orchestrator.submissions.firebase import account_key

logger = logging.getLogger("orchestrator.adopt")


def _swap(value, old: UUID, new: UUID):
    if isinstance(value, UUID):
        return new if value == old else value
    if isinstance(value, dict):
        return {k: _swap(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_swap(v, old, new) for v in value]
    return value


async def adopt_unlinked_game(store: Store, uid: str, email: str | None) -> bool:
    """Move a placeholder game onto ``uid``. True when one was moved.

    ``email`` must be verified. The match is the same dot-insensitive key the
    import uses, and the placeholder must be flagged ``dummy``. Nothing happens
    when the account already has a record of its own.
    """

    if not email:
        return False
    key = account_key(email)
    new = store.player(uid).id
    if await store.db.players.find_one({"_id": new}, {"_id": 1}) is not None:
        return False
    candidates = [
        document
        async for document in store.db.players.find({"dummy": True})
        if isinstance(document.get("email"), str)
        and account_key(document["email"]) == key
    ]
    if len(candidates) != 1:
        return False
    old_doc = candidates[0]
    old = old_doc["_id"]
    for name in await store.db.list_collection_names():
        collection = store.db[name]
        async for document in collection.find():
            moved = _swap(document, old, new)
            if moved == document:
                continue
            if name == "players":
                moved.update(firebase_uid=uid, dummy=False)
            if moved["_id"] != document["_id"]:
                await collection.insert_one(moved)
                await collection.delete_one({"_id": document["_id"]})
            else:
                await collection.replace_one({"_id": document["_id"]}, moved)
    logger.info("adopted placeholder game %s for %s", old, new)
    return True
