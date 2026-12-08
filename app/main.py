import json
import logging
import sys
import time
import uuid
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pymongo import UpdateOne
from redis.exceptions import RedisError

from app.schemas import (
    CategoryFeedResponse,
    CreateCommentRequest,
    CreateCommentResponse,
    DashboardResponse,
    ErrorDetail,
    ErrorResponse,
    HealthResponse,
    MetricsResponse,
    OutboxDispatchResponse,
    PublishArticleRequest,
    PublishArticleResponse,
    SourceAnalyticsResponse,
    TrendingItem,
    TrendingResponse,
    UpdateStatusRequest,
    UpdateStatusResponse,
    ViewArticleRequest,
    ViewArticleResponse,
)
from app.storage import (
    LUA_RATE_LIMIT,
    LUA_REGISTER_UNIQUE_VIEW,
    cache_get_or_load,
    get_mongo_db,
    get_pg_conn,
    get_redis_master,
    get_redis_slave,
    metrics,
)

logger = logging.getLogger("news_aggregator_api")
logger.setLevel(logging.INFO)
handler = logging.StreamHandler(sys.stdout)
logger.handlers = [handler]


def log_event(level: str, correlation_id: str, message: str, **extra):
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": level,
        "correlation_id": correlation_id,
        "message": message,
        **extra,
    }
    logger.info(json.dumps(entry, ensure_ascii=False, default=str))


app = FastAPI(
    title="Polyglot News Aggregator API",
    version="1.0.0",
    description="Единая полиглотная система (PostgreSQL SSOT + MongoDB Sharded + Redis HA/Sentinel).",
)


@app.middleware("http")
async def correlation_middleware(request: Request, call_next):
    corr_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
    request.state.correlation_id = corr_id
    t0 = time.perf_counter()
    response = await call_next(request)
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    response.headers["X-Correlation-ID"] = corr_id
    log_event(
        "INFO",
        corr_id,
        "http_request",
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        duration_ms=duration_ms,
    )
    return response


def build_error_response(status_code: int, code: str, message: str, corr_id: str, details=None):
    payload = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=message,
            details=details,
            correlation_id=corr_id,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
    )
    return JSONResponse(status_code=status_code, content=payload.model_dump(), headers={"X-Correlation-ID": corr_id})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    corr_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
    return build_error_response(422, "VALIDATION_ERROR", "Некорректные входные данные", corr_id, exc.errors())


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    corr_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
    code_map = {404: "NOT_FOUND", 409: "CONFLICT", 429: "RATE_LIMIT_EXCEEDED", 503: "STORAGE_UNAVAILABLE"}
    err_code = code_map.get(exc.status_code, "HTTP_ERROR")
    return build_error_response(exc.status_code, err_code, str(exc.detail), corr_id)


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    corr_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
    log_event("ERROR", corr_id, "unhandled_exception", error=str(exc))
    return build_error_response(500, "INTERNAL_ERROR", "Внутренняя ошибка сервиса", corr_id, str(exc))


def _sync_article_to_mongo(pg_cur, legacy_id: int):
    pg_cur.execute(
        """
        SELECT n.news_id, n.title, n.summary, n.external_url, n.status, n.published_at, n.created_at,
               s.source_id, s.name AS source_name, s.url AS source_url, s.type AS source_type,
               COALESCE(json_agg(jsonb_build_object('category_id', c.category_id, 'name', c.name))
                        FILTER (WHERE c.category_id IS NOT NULL), '[]') AS categories
        FROM news n
        JOIN sources s ON n.source_id = s.source_id
        LEFT JOIN news_categories nc ON n.news_id = nc.news_id
        LEFT JOIN categories c ON nc.category_id = c.category_id
        WHERE n.news_id = %s
        GROUP BY n.news_id, s.source_id, s.name, s.url, s.type
        """,
        (legacy_id,),
    )
    row = pg_cur.fetchone()
    if not row:
        return False

    now_utc = datetime.now(timezone.utc)
    doc = {
        "legacy_id": int(row["news_id"]),
        "title": row["title"],
        "summary": row["summary"],
        "content": row["summary"],
        "external_url": row["external_url"],
        "status": row["status"],
        "published_at": row["published_at"],
        "created_at": row["created_at"],
        "updated_at": now_utc,
        "source": {
            "source_id": int(row["source_id"]),
            "name": row["source_name"],
            "url": row["source_url"],
            "type": row["source_type"],
        },
        "categories": row["categories"],
        "tags": ["news"],
        "metrics": {"views_count": 0, "favorites_count": 0, "comments_count": 0},
        "schema_version": 1,
    }
    db = get_mongo_db()
    db.articles.update_one(
        {"source.source_id": int(row["source_id"]), "legacy_id": int(row["news_id"])},
        {"$set": doc},
        upsert=True,
    )
    return True


def _invalidate_redis_keys(keys: list) -> bool:
    try:
        r = get_redis_master()
        if keys:
            r.delete(*keys)
        return True
    except RedisError:
        return False


@app.get("/health", response_model=HealthResponse, tags=["System"])
def health_check():
    pg_state, mongo_state, redis_state, redis_role = "down", "down", "down", "unknown"
    try:
        conn = get_pg_conn()
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        conn.close()
        pg_state = "up"
    except Exception:
        pass

    try:
        get_mongo_db().command("ping")
        mongo_state = "up"
    except Exception:
        pass

    try:
        r = get_redis_master()
        r.ping()
        role_info = r.role()
        redis_role = str(role_info[0]) if role_info else "master"
        redis_state = "up"
    except Exception:
        pass

    overall = "healthy" if pg_state == "up" and mongo_state == "up" and redis_state == "up" else "degraded"
    return HealthResponse(
        status=overall, postgres=pg_state, mongodb=mongo_state, redis=redis_state, redis_role=redis_role
    )


@app.get("/api/v1/observability/metrics", response_model=MetricsResponse, tags=["Observability"])
def get_cache_metrics():
    return MetricsResponse(**metrics.snapshot())


@app.post("/api/v1/articles/publish", response_model=PublishArticleResponse, tags=["Mutations"])
def publish_article(req: PublishArticleRequest, request: Request):
    corr_id = request.state.correlation_id
    dup_detected = False
    try:
        r = get_redis_master()
        added = r.sadd("dedup:articles:urls", req.external_url)
        r.expire("dedup:articles:urls", 86400)
        dup_detected = added == 0
    except RedisError:
        log_event("WARN", corr_id, "redis_dedup_unavailable")

    conn = get_pg_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT source_id FROM sources WHERE source_id = %s", (req.source_id,))
                if not cur.fetchone():
                    raise HTTPException(status_code=404, detail=f"Источник source_id={req.source_id} не найден")
                cur.execute("SELECT category_id FROM categories WHERE category_id = %s", (req.category_id,))
                if not cur.fetchone():
                    raise HTTPException(status_code=404, detail=f"Категория category_id={req.category_id} не найдена")

                now_utc = datetime.now(timezone.utc)
                cur.execute(
                    """
                    INSERT INTO news (source_id, title, summary, external_url, status, published_at)
                    VALUES (%s, %s, %s, %s, 'active', %s)
                    RETURNING news_id
                    """,
                    (req.source_id, req.title, req.summary, req.external_url, now_utc),
                )
                legacy_id = int(cur.fetchone()["news_id"])
                cur.execute(
                    "INSERT INTO news_categories (news_id, category_id) VALUES (%s, %s)",
                    (legacy_id, req.category_id),
                )
                outbox_payload = json.dumps(
                    {"legacy_id": legacy_id, "source_id": req.source_id, "category_id": req.category_id, "tags": req.tags}
                )
                cur.execute(
                    """
                    INSERT INTO outbox_events (aggregate_type, aggregate_id, event_type, payload, correlation_id, status)
                    VALUES ('article', %s, 'ArticlePublished', %s::jsonb, %s, 'processed')
                    RETURNING event_id
                    """,
                    (legacy_id, outbox_payload, corr_id),
                )
                outbox_id = int(cur.fetchone()["event_id"])
                mongo_ok = _sync_article_to_mongo(cur, legacy_id)
                if mongo_ok and req.tags:
                    get_mongo_db().articles.update_one(
                        {"source.source_id": req.source_id, "legacy_id": legacy_id},
                        {"$set": {"tags": req.tags}},
                    )
                cur.execute("UPDATE outbox_events SET processed_at = NOW() WHERE event_id = %s", (outbox_id,))
    finally:
        conn.close()

    cache_invalidated = _invalidate_redis_keys(
        [f"cache:feed:cat:{req.category_id}:top20", f"cache:report:source:{req.source_id}"]
    )
    return PublishArticleResponse(
        legacy_id=legacy_id,
        outbox_event_id=outbox_id,
        duplicate_url_detected=dup_detected,
        mongodb_synced=mongo_ok,
        cache_invalidated=cache_invalidated,
        correlation_id=corr_id,
    )


@app.post("/api/v1/articles/{legacy_id}/view", response_model=ViewArticleResponse, tags=["Mutations"])
def register_article_view(legacy_id: int = Path(..., gt=0), req: ViewArticleRequest = ...):
    db = get_mongo_db()
    article = db.articles.find_one({"legacy_id": legacy_id}, {"_id": 1, "source.source_id": 1, "metrics.views_count": 1})
    if not article:
        raise HTTPException(status_code=404, detail=f"Статья legacy_id={legacy_id} не найдена")

    date_bucket = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dedup_key = f"dedup:views:{legacy_id}"
    views_key = f"article:views:{legacy_id}"
    trending_key = f"trending:articles:{date_bucket}"

    try:
        r = get_redis_master()
        lua = r.register_script(LUA_REGISTER_UNIQUE_VIEW)
        res = lua(keys=[dedup_key, views_key, trending_key], args=[str(req.user_id), str(legacy_id), 86400, 172800])
        added = int(res[0])
        views_count = int(res[1])
        score = float(res[2])
        if added == 1:
            db.articles.update_one(
                {"source.source_id": article["source"]["source_id"], "legacy_id": legacy_id},
                {"$inc": {"metrics.views_count": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
            )
        return ViewArticleResponse(
            legacy_id=legacy_id,
            unique_view_recorded=bool(added),
            views_count=views_count,
            daily_trending_score=score,
            storage_mode="redis_lua_atomic",
        )
    except RedisError:
        db.articles.update_one(
            {"source.source_id": article["source"]["source_id"], "legacy_id": legacy_id},
            {"$inc": {"metrics.views_count": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
        )
        new_views = int(article.get("metrics", {}).get("views_count", 0)) + 1
        return ViewArticleResponse(
            legacy_id=legacy_id,
            unique_view_recorded=True,
            views_count=new_views,
            daily_trending_score=float(new_views),
            storage_mode="mongodb_fallback",
        )


@app.post("/api/v1/articles/{legacy_id}/comments", response_model=CreateCommentResponse, tags=["Mutations"])
def add_comment(legacy_id: int = Path(..., gt=0), req: CreateCommentRequest = ...):
    db = get_mongo_db()
    article = db.articles.find_one({"legacy_id": legacy_id}, {"_id": 1, "source.source_id": 1, "metrics.comments_count": 1})
    if not article:
        raise HTTPException(status_code=404, detail=f"Статья legacy_id={legacy_id} не найдена")

    remaining = 5
    try:
        r = get_redis_master()
        rl = r.register_script(LUA_RATE_LIMIT)
        allowed, current, rem = rl(keys=[f"ratelimit:comment:user:{req.user_id}"], args=[60, 5])
        if int(allowed) == 0:
            raise HTTPException(status_code=429, detail="Превышен лимит комментариев: максимум 5 в минуту")
        remaining = max(0, int(rem))
    except RedisError:
        pass

    now_utc = datetime.now(timezone.utc)
    ins = db.comments.insert_one(
        {
            "article_id": article["_id"],
            "parent_comment_id": None,
            "author": {"user_id": req.user_id, "name": req.author_name},
            "content": req.content,
            "status": "published",
            "likes_count": 0,
            "created_at": now_utc,
            "schema_version": 1,
        }
    )
    db.articles.update_one(
        {"source.source_id": article["source"]["source_id"], "legacy_id": legacy_id},
        {"$inc": {"metrics.comments_count": 1}, "$set": {"updated_at": now_utc}},
    )
    _invalidate_redis_keys([f"cache:article:{legacy_id}"])
    new_cnt = int(article.get("metrics", {}).get("comments_count", 0)) + 1
    return CreateCommentResponse(
        comment_id=str(ins.inserted_id),
        article_legacy_id=legacy_id,
        rate_limit_remaining=remaining,
        comments_count=new_cnt,
    )


@app.patch("/api/v1/articles/{legacy_id}/status", response_model=UpdateStatusResponse, tags=["Mutations"])
def update_article_status(legacy_id: int = Path(..., gt=0), req: UpdateStatusRequest = ..., request: Request = ...):
    corr_id = request.state.correlation_id
    conn = get_pg_conn()
    source_id = None
    cat_ids = []
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE news SET status = %s WHERE news_id = %s RETURNING source_id", (req.status, legacy_id))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail=f"Статья legacy_id={legacy_id} не найдена в PostgreSQL")
                source_id = int(row["source_id"])
                cur.execute("SELECT category_id FROM news_categories WHERE news_id = %s", (legacy_id,))
                cat_ids = [int(r["category_id"]) for r in cur.fetchall()]
                payload = json.dumps({"legacy_id": legacy_id, "new_status": req.status, "source_id": source_id})
                cur.execute(
                    """
                    INSERT INTO outbox_events (aggregate_type, aggregate_id, event_type, payload, correlation_id, status)
                    VALUES ('article', %s, 'ArticleStatusUpdated', %s::jsonb, %s, 'processed')
                    RETURNING event_id
                    """,
                    (legacy_id, payload, corr_id),
                )
                outbox_id = int(cur.fetchone()["event_id"])
                cur.execute("UPDATE outbox_events SET processed_at = NOW() WHERE event_id = %s", (outbox_id,))
    finally:
        conn.close()

    res = get_mongo_db().articles.update_one(
        {"source.source_id": source_id, "legacy_id": legacy_id},
        {"$set": {"status": req.status, "updated_at": datetime.now(timezone.utc)}},
    )
    keys = [f"cache:article:{legacy_id}", f"cache:report:source:{source_id}"] + [
        f"cache:feed:cat:{cid}:top20" for cid in cat_ids
    ]
    inv = _invalidate_redis_keys(keys)
    return UpdateStatusResponse(
        legacy_id=legacy_id,
        new_status=req.status,
        outbox_event_id=outbox_id,
        mongodb_synced=res.matched_count > 0,
        cache_invalidated=inv,
    )


@app.post("/api/v1/outbox/dispatch", response_model=OutboxDispatchResponse, tags=["Outbox"])
def dispatch_pending_outbox():
    conn = get_pg_conn()
    dispatched = []
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT event_id, aggregate_id FROM outbox_events WHERE status = 'pending' ORDER BY event_id LIMIT 50 FOR UPDATE SKIP LOCKED"
                )
                rows = cur.fetchall()
                for row in rows:
                    _sync_article_to_mongo(cur, int(row["aggregate_id"]))
                    cur.execute(
                        "UPDATE outbox_events SET status = 'processed', processed_at = NOW() WHERE event_id = %s",
                        (row["event_id"],),
                    )
                    dispatched.append(int(row["event_id"]))
    finally:
        conn.close()
    return OutboxDispatchResponse(dispatched_count=len(dispatched), event_ids=dispatched)


@app.get("/api/v1/feeds/category/{category_id}/top", response_model=CategoryFeedResponse, tags=["Analytics"])
def get_category_top_feed(response: Response, category_id: int = Path(..., ge=1, le=20)):
    cache_key = f"cache:feed:cat:{category_id}:top20"

    def loader():
        cursor = (
            get_mongo_db()
            .articles.find(
                {"status": "active", "categories.category_id": category_id},
                {"legacy_id": 1, "title": 1, "source.name": 1, "status": 1, "metrics.views_count": 1, "published_at": 1},
            )
            .sort("metrics.views_count", -1)
            .limit(20)
        )
        items = []
        for doc in cursor:
            items.append(
                {
                    "legacy_id": int(doc["legacy_id"]),
                    "title": doc["title"],
                    "source_name": doc["source"]["name"],
                    "status": doc["status"],
                    "views_count": int(doc.get("metrics", {}).get("views_count", 0)),
                    "published_at": doc.get("published_at"),
                }
            )
        return items

    data, cache_status, latency_ms = cache_get_or_load(cache_key, loader)
    response.headers["X-Cache"] = cache_status
    return CategoryFeedResponse(category_id=category_id, cache_status=cache_status, latency_ms=latency_ms, items=data)


@app.get("/api/v1/analytics/sources/{source_id}", response_model=SourceAnalyticsResponse, tags=["Analytics"])
def get_source_analytics(response: Response, source_id: int = Path(..., gt=0)):
    cache_key = f"cache:report:source:{source_id}"

    def loader():
        db = get_mongo_db()
        docs = list(
            db.report_source_category.find({"_id.source_id": source_id}).sort("total_views", -1)
        )
        if not docs:
            pipeline = [
                {"$match": {"source.source_id": source_id, "status": {"$in": ["active", "archived"]}}},
                {"$unwind": "$categories"},
                {
                    "$group": {
                        "_id": {"source_id": "$source.source_id", "category_id": "$categories.category_id"},
                        "category_name": {"$first": "$categories.name"},
                        "articles_count": {"$sum": 1},
                        "active_count": {"$sum": {"$cond": [{"$eq": ["$status", "active"]}, 1, 0]}},
                        "total_views": {"$sum": "$metrics.views_count"},
                        "avg_views": {"$avg": "$metrics.views_count"},
                    }
                },
                {"$sort": {"total_views": -1}},
            ]
            docs = list(db.articles.aggregate(pipeline))
        return [
            {
                "category_id": int(d["_id"]["category_id"]),
                "category_name": d.get("category_name", "Unknown"),
                "articles_count": int(d["articles_count"]),
                "active_count": int(d["active_count"]),
                "total_views": int(d["total_views"]),
                "avg_views": round(float(d["avg_views"]), 2),
            }
            for d in docs
        ]

    data, cache_status, latency_ms = cache_get_or_load(cache_key, loader)
    response.headers["X-Cache"] = cache_status
    return SourceAnalyticsResponse(source_id=source_id, cache_status=cache_status, latency_ms=latency_ms, categories=data)


@app.get("/api/v1/analytics/trending", response_model=TrendingResponse, tags=["Analytics"])
def get_trending_articles(limit: int = Query(default=10, ge=1, le=50)):
    date_bucket = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    trending_key = f"trending:articles:{date_bucket}"
    db = get_mongo_db()

    try:
        r = get_redis_slave()
        pairs = r.zrevrange(trending_key, 0, limit - 1, withscores=True)
        if pairs:
            id_list = [int(pid) for pid, _ in pairs]
            docs = {
                int(d["legacy_id"]): d
                for d in db.articles.find(
                    {"legacy_id": {"$in": id_list}},
                    {"legacy_id": 1, "title": 1, "source.name": 1},
                )
            }
            items = []
            for rank, (pid, score) in enumerate(pairs, 1):
                lid = int(pid)
                art = docs.get(lid, {})
                items.append(
                    TrendingItem(
                        rank=rank,
                        legacy_id=lid,
                        title=art.get("title", f"Статья #{lid}"),
                        source_name=art.get("source", {}).get("name", "Источник"),
                        score=float(score),
                    )
                )
            return TrendingResponse(date_bucket=date_bucket, storage_mode="redis_replica_zset", items=items)
    except RedisError:
        pass

    cursor = (
        db.articles.find(
            {"status": "active"}, {"legacy_id": 1, "title": 1, "source.name": 1, "metrics.views_count": 1}
        )
        .sort("metrics.views_count", -1)
        .limit(limit)
    )
    items = [
        TrendingItem(
            rank=idx,
            legacy_id=int(d["legacy_id"]),
            title=d["title"],
            source_name=d["source"]["name"],
            score=float(d.get("metrics", {}).get("views_count", 0)),
        )
        for idx, d in enumerate(cursor, 1)
    ]
    return TrendingResponse(date_bucket=date_bucket, storage_mode="mongodb_fallback", items=items)


@app.get("/api/v1/analytics/dashboard/{legacy_id}", response_model=DashboardResponse, tags=["Analytics"])
def get_article_dashboard(legacy_id: int = Path(..., gt=0)):
    db = get_mongo_db()
    article = db.articles.find_one({"legacy_id": legacy_id})
    if not article:
        raise HTTPException(status_code=404, detail=f"Статья legacy_id={legacy_id} не найдена")

    source_id = int(article["source"]["source_id"])
    pg_active = True
    pg_subs = 0
    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT is_active FROM sources WHERE source_id = %s", (source_id,))
            srow = cur.fetchone()
            if srow:
                pg_active = bool(srow["is_active"])
            cur.execute("SELECT COUNT(*) AS cnt FROM subscriptions WHERE source_id = %s", (source_id,))
            pg_subs = int(cur.fetchone()["cnt"])
    finally:
        conn.close()

    comments = [
        {
            "comment_id": str(c["_id"]),
            "author": c.get("author", {}).get("name"),
            "content": c.get("content"),
            "likes": int(c.get("likes_count", 0)),
        }
        for c in db.comments.find({"article_id": article["_id"]}).sort("created_at", -1).limit(5)
    ]

    live_views = None
    trending_score = None
    date_bucket = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        r = get_redis_slave()
        v = r.get(f"article:views:{legacy_id}")
        s = r.zscore(f"trending:articles:{date_bucket}", str(legacy_id))
        live_views = int(v) if v is not None else int(article.get("metrics", {}).get("views_count", 0))
        trending_score = float(s) if s is not None else 0.0
    except RedisError:
        pass

    return DashboardResponse(
        legacy_id=legacy_id,
        title=article["title"],
        postgres_source_active=pg_active,
        postgres_source_subscribers=pg_subs,
        mongo_status=article["status"],
        mongo_tags=article.get("tags", []),
        mongo_recent_comments=comments,
        redis_live_views=live_views,
        redis_trending_score=trending_score,
    )
