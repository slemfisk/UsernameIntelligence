import asyncio
from typing import Annotated

from fastapi import APIRouter, Query

from username_intel.api.dependencies import CurrentPrincipal, Services
from username_intel.api.errors import ApiError
from username_intel.api.schemas import (
    ERROR_RESPONSES,
    CategoriesOut,
    CategoryOut,
    SiteOut,
    SitesPage,
)
from username_intel.evaluation.readiness import DatasetReadiness, assess_dataset
from username_intel.evaluation.report import load_report
from username_intel.models import Category

router = APIRouter(prefix="/api/v1", tags=["sites"], responses=ERROR_RESPONSES)


def page_limit(services: Services, limit: int | None) -> int:
    limits = services.settings.limits
    if limit is None:
        return limits.default_page_size
    if limit > limits.max_page_size:
        raise ApiError(422, "limit_too_high", f"limit must be at most {limits.max_page_size}")
    return limit


@router.get("/sites", response_model=SitesPage, summary="Enabled sites in the loaded dataset")
async def list_sites(
    principal: CurrentPrincipal,
    services: Services,
    category: Annotated[list[Category] | None, Query()] = None,
    include_nsfw: bool = False,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> SitesPage:
    size = page_limit(services, limit)
    registry = services.registry
    selected = registry.select(category, include_nsfw=include_nsfw)
    page = selected[offset : offset + size]
    return SitesPage(
        dataset_version=registry.version,
        dataset_sha256=registry.sha256,
        offset=offset,
        limit=size,
        total=len(selected),
        next_offset=offset + size if offset + size < len(selected) else None,
        items=[SiteOut(id=s.id, name=s.name, category=s.category) for s in page],
    )


@router.get("/categories", response_model=CategoriesOut, summary="Categories with site counts")
async def list_categories(principal: CurrentPrincipal, services: Services) -> CategoriesOut:
    counts = services.registry.category_counts()
    return CategoriesOut(
        dataset_version=services.registry.version,
        items=[CategoryOut(category=c, sites=n) for c, n in counts.items()],
    )


def _readiness(services: Services) -> DatasetReadiness:
    settings = services.settings
    live, problem = None, None
    if settings.live_report_path is not None:
        try:
            live = load_report(settings.live_report_path)
        except (OSError, ValueError):
            problem = "live report configured but unreadable"
    report = assess_dataset(settings.dataset_path, live, services.registry.policy)
    return report.model_copy(update={"live_report_ignored": problem}) if problem else report


@router.get(
    "/datasets/readiness",
    response_model=DatasetReadiness,
    summary="Per-site release readiness of the loaded dataset (never assumed)",
)
async def dataset_readiness(principal: CurrentPrincipal, services: Services) -> DatasetReadiness:
    if services.readiness is None:
        services.readiness = await asyncio.to_thread(_readiness, services)
    if services.readiness.dataset_sha256 != services.registry.sha256:
        # the file on disk is not the dataset this process loaded: describing it would mislead
        raise ApiError(503, "readiness_unavailable", "the dataset file changed since start")
    return services.readiness
