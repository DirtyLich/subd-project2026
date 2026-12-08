from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Optional[Any] = None
    correlation_id: str
    timestamp: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class PublishArticleRequest(BaseModel):
    source_id: int = Field(..., gt=0)
    category_id: int = Field(..., ge=1, le=20)
    title: str = Field(..., min_length=5, max_length=300)
    summary: Optional[str] = Field(default=None, max_length=2000)
    external_url: str = Field(..., pattern=r"^https?://.+")
    tags: List[str] = Field(default_factory=lambda: ["news"])


class PublishArticleResponse(BaseModel):
    legacy_id: int
    outbox_event_id: int
    duplicate_url_detected: bool
    mongodb_synced: bool
    cache_invalidated: bool
    correlation_id: str


class ViewArticleRequest(BaseModel):
    user_id: int = Field(..., gt=0)


class ViewArticleResponse(BaseModel):
    legacy_id: int
    unique_view_recorded: bool
    views_count: int
    daily_trending_score: float
    storage_mode: str


class CreateCommentRequest(BaseModel):
    user_id: int = Field(..., gt=0)
    author_name: str = Field(..., min_length=2, max_length=100)
    content: str = Field(..., min_length=1, max_length=2000)


class CreateCommentResponse(BaseModel):
    comment_id: str
    article_legacy_id: int
    rate_limit_remaining: int
    comments_count: int


class UpdateStatusRequest(BaseModel):
    status: str = Field(..., pattern=r"^(active|hidden|duplicate|archived)$")


class UpdateStatusResponse(BaseModel):
    legacy_id: int
    new_status: str
    outbox_event_id: int
    mongodb_synced: bool
    cache_invalidated: bool


class FeedArticleItem(BaseModel):
    legacy_id: int
    title: str
    source_name: str
    status: str
    views_count: int
    published_at: Optional[datetime] = None


class CategoryFeedResponse(BaseModel):
    category_id: int
    cache_status: str
    latency_ms: float
    items: List[FeedArticleItem]


class SourceCategoryMetric(BaseModel):
    category_id: int
    category_name: str
    articles_count: int
    active_count: int
    total_views: int
    avg_views: float


class SourceAnalyticsResponse(BaseModel):
    source_id: int
    cache_status: str
    latency_ms: float
    categories: List[SourceCategoryMetric]


class TrendingItem(BaseModel):
    rank: int
    legacy_id: int
    title: str
    source_name: str
    score: float


class TrendingResponse(BaseModel):
    date_bucket: str
    storage_mode: str
    items: List[TrendingItem]


class DashboardResponse(BaseModel):
    legacy_id: int
    title: str
    postgres_source_active: bool
    postgres_source_subscribers: int
    mongo_status: str
    mongo_tags: List[str]
    mongo_recent_comments: List[Dict[str, Any]]
    redis_live_views: Optional[int]
    redis_trending_score: Optional[float]


class OutboxDispatchResponse(BaseModel):
    dispatched_count: int
    event_ids: List[int]


class MetricsResponse(BaseModel):
    cache_hits: int
    cache_misses: int
    cache_fallbacks: int
    stampede_waits: int
    hit_rate_percent: float
    miss_rate_percent: float
    avg_hit_ms: float
    avg_miss_ms: float


class HealthResponse(BaseModel):
    status: str
    postgres: str
    mongodb: str
    redis: str
    redis_role: str
