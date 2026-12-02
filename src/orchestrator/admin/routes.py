"""Admin student roster: one request for games, stats, and Firebase profiles."""

from dataclasses import dataclass, replace

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from orchestrator.auth import AdminRequired
from orchestrator.avatars.present import avatar_href
from orchestrator.dependencies import ComparisonsDep, StoreDep
from orchestrator.submissions.firebase import FirebaseUnavailable
from orchestrator.submissions.routes import get_users
from orchestrator.submissions.service import AdminStudent, admin_students

router = APIRouter(prefix="/admin")


@router.get("/students")
async def list_admin_students(
    store: StoreDep,
    comparisons: ComparisonsDep,
    request: Request,
    _admin: AdminRequired,
) -> list[AdminStudent]:
    try:
        rows = await admin_students(
            store,
            get_users(request),
            request.app.state.settings.admin_emails,
            await comparisons.standings(),
        )
    except FirebaseUnavailable as error:
        raise HTTPException(502, "could not reach firebase") from error
    return [
        replace(row, photo=avatar_href(request, row.id)) if row.photo else row
        for row in rows
    ]


@dataclass(frozen=True)
class SearchMatch:
    path: str
    line: int
    text: str


@dataclass(frozen=True)
class SearchHit:
    game: UUID
    game_name: str | None
    matches: list[SearchMatch]


@router.get("/search")
async def search_games(
    q: str, store: StoreDep, _admin: AdminRequired
) -> list[SearchHit]:
    """Games whose latest saved files contain ``q``, ignoring case."""

    query = q.strip()
    if len(query) < 2:
        raise HTTPException(400, "query too short")
    return [
        SearchHit(game, name, [SearchMatch(*match) for match in matches])
        for game, name, matches in await store.search_files(query)
    ]
