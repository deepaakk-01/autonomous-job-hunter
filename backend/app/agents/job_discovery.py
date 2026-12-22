"""Bounded job discovery over public postings using current role suggestions."""

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import zip_longest
from typing import NotRequired, Protocol, TypedDict
from urllib.parse import parse_qs, urlsplit

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from app.integrations.job_boards import Board, JobConnector, Listing, SourceReport
from app.agents.discovery_terms import Tokens, match_reason, search_variants, short_occupation_aliases, variants

MAX_RESULTS = 60
MAX_BOARDS = 24
SOURCE_WORKERS = 3


class DiscoveryRole(Protocol):
    @property
    def role_title(self) -> str: ...

    @property
    def suggested_search_terms(self) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class Context:
    profile_version: int
    roles: tuple[DiscoveryRole, ...]


class DiscoveredJob(Listing):
    match_reason: str


class DiscoveryMetrics(BaseModel):
    sources_configured: int
    sources_selected: int
    sources_attempted: int
    sources_unattempted: int
    sources_succeeded: int
    sources_partial: int
    sources_failed: int
    sources_truncated: int
    sources_omitted_by_limit: int
    raw_postings: int
    valid_postings: int
    malformed: int
    records_limited: int
    unlisted: int
    normalized_terms: int
    relevance_excluded: int
    results_omitted_by_limit: int
    results_returned: int


class DiscoveryResult(BaseModel):
    profile_version: int
    sources: list[SourceReport]
    jobs: list[DiscoveredJob]
    duplicate_count: int
    result_limit_reached: bool
    metrics: DiscoveryMetrics


class RolesRequired(Exception):
    pass


class StaleDiscovery(Exception):
    pass


class _State(TypedDict):
    context: Context
    terms: NotRequired[tuple[Tokens, ...]]
    sources: NotRequired[list[SourceReport]]
    listings: NotRequired[list[Listing]]
    result: NotRequired[DiscoveryResult]


def plan_terms(roles: Sequence[DiscoveryRole]) -> tuple[Tokens, ...]:
    terms: dict[Tokens, None] = {}
    for role in roles:
        terms.update(dict.fromkeys(variants(role.role_title)))
        terms.update(dict.fromkeys((alias,) for alias in short_occupation_aliases(role.role_title)))
        for term in role.suggested_search_terms[:6]:
            terms.update(dict.fromkeys(search_variants(term)))
    return tuple(terms)


def select_boards(boards: Sequence[Board], rotation: int) -> tuple[Board, ...]:
    """Mix providers and rotate the board window on successive runs."""
    by_provider: dict[str, list[Board]] = {}
    for board in dict.fromkeys(boards):
        by_provider.setdefault(board.provider, []).append(board)
    groups = []
    for group in by_provider.values():
        india = [board for board in group if board.india_advertised]
        other = [board for board in group if not board.india_advertised]
        mixed = [board for row in zip_longest(india, other) for board in row if board is not None]
        offset = rotation % len(mixed)
        groups.append(mixed[offset:] + mixed[:offset])
    return tuple(board for row in zip_longest(*groups) for board in row if board is not None)[:MAX_BOARDS]


def discover(
    load_context: Callable[[], Context | None],
    boards: Sequence[Board],
    connector: JobConnector,
    *,
    result_limit: int | None = MAX_RESULTS,
    sources_configured: int | None = None,
    extra_sources: Callable[[], list[tuple[SourceReport, list[Listing]]]] | None = None,
    extra_phrases: tuple[Tokens, ...] = (),
    observe_sources: Callable[[list[tuple[SourceReport, list[Listing]]]], None] | None = None,
) -> DiscoveryResult:
    context = load_context()
    if context is None or not context.roles:
        raise RolesRequired
    unique_boards = tuple(dict.fromkeys(boards))
    selected_boards = unique_boards[:MAX_BOARDS]

    def plan(state: _State) -> dict:
        return {"terms": (*plan_terms(state["context"].roles), *extra_phrases)}

    def retrieve(_state: _State) -> dict:
        with ThreadPoolExecutor(max_workers=SOURCE_WORKERS) as pool:
            extra = pool.submit(extra_sources) if extra_sources else None
            results = list(pool.map(connector.retrieve, selected_boards))
            if extra:
                results.extend(extra.result())
        if observe_sources:
            observe_sources(results)
        reports = [report for report, _ in results]
        # Interleave boards before applying the display cap.
        listings = [item for row in zip_longest(*(jobs for _, jobs in results)) for item in row if item is not None]
        return {"sources": reports, "listings": listings}

    def filter_listings(state: _State) -> dict:
        ids, urls, jobs = set(), set(), []
        duplicates, excluded = 0, 0
        for job in state["listings"]:
            reason = match_reason(job.job_title, job.description, state["terms"])
            if reason is None:
                excluded += 1
                continue
            key = (job.source_key, job.external_job_id)
            url = urlsplit(job.source_url)
            # The adapters verify that these hosts and paths identify the posting.
            query_identity = tuple(sorted(set(parse_qs(url.query).get("gh_jid", ()))))
            url_key = (url.netloc.lower().removeprefix("www."), url.path.rstrip("/"), query_identity, url.fragment)
            if key in ids or url_key in urls:
                duplicates += 1
                continue
            ids.add(key)
            urls.add(url_key)
            jobs.append(DiscoveredJob(**job.model_dump(), match_reason=reason))
        sources = state["sources"]
        returned = jobs[:result_limit]
        attempted = sum(source.attempted for source in sources)
        complete = sum(source.attempted and not source.error and not source.truncated for source in sources)
        partial = sum(source.attempted and (source.error or source.truncated)
                      and (source.retrieved > 0 or (source.raw_postings > 0 and source.truncated))
                      for source in sources)
        configured = sources_configured if sources_configured is not None else max(len(unique_boards), len(sources))
        metrics = DiscoveryMetrics(
            sources_configured=configured, sources_selected=len(sources), sources_attempted=attempted,
            sources_unattempted=len(sources) - attempted, sources_succeeded=complete, sources_partial=partial,
            sources_failed=attempted - complete - partial,
            sources_truncated=sum(source.truncated for source in sources),
            sources_omitted_by_limit=max(0, configured - len(sources)),
            raw_postings=sum(source.raw_postings for source in sources), valid_postings=len(state["listings"]),
            malformed=sum(source.malformed for source in sources),
            records_limited=sum(source.records_limited for source in sources),
            unlisted=sum(source.unlisted for source in sources),
            normalized_terms=len(state["terms"]), relevance_excluded=excluded,
            results_omitted_by_limit=len(jobs) - len(returned), results_returned=len(returned),
        )
        return {"result": DiscoveryResult(
            profile_version=state["context"].profile_version, sources=sources, metrics=metrics,
            jobs=returned, duplicate_count=duplicates, result_limit_reached=len(jobs) > len(returned),
        )}

    def recheck(state: _State) -> dict:
        if load_context() != state["context"]:
            raise StaleDiscovery
        return {}

    graph = StateGraph(_State)
    graph.add_node("plan", plan)
    graph.add_node("retrieve", retrieve)
    graph.add_node("filter", filter_listings)
    graph.add_node("recheck", recheck)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "retrieve")
    graph.add_edge("retrieve", "filter")
    graph.add_edge("filter", "recheck")
    graph.add_edge("recheck", END)
    return graph.compile().invoke({"context": context})["result"]
