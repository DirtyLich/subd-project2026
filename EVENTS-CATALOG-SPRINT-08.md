# Каталог будущих бизнес-событий и Transactional Outbox (Спринт 8)

Для перехода к асинхронной событийной архитектуре (Kafka / RabbitMQ в следующих итерациях) в PostgreSQL добавлена таблица [`migrations/V5__add_outbox_table.sql`](file:///mnt/c/Users/PC/OneDrive/Desktop/SQL/migrations/V5__add_outbox_table.sql) (`outbox_events`), куда бизнес-события записываются в той же ACID-транзакции, что и изменения мастер-данных.

| Событие (`event_type`) | Агрегат (`aggregate_type`) | Триггер (Endpoint) | Полезная нагрузка (`payload JSONB`) | Потребители события (Target Consumers) | Гарантия доставки |
|---|---|---|---|---|---|
| **`ArticlePublished`** | `article` | `POST /api/v1/articles/publish` | `legacy_id`, `source_id`, `category_id`, `tags` | MongoDB Read Projection Sync, Search Indexer, Redis Cache Invalidator (`cache:feed:cat:*`) | At-Least-Once (Outbox `FOR UPDATE SKIP LOCKED`) |
| **`ArticleStatusUpdated`** | `article` | `PATCH /api/v1/articles/{id}/status` | `legacy_id`, `new_status`, `source_id` | MongoDB Status Sync, Экстренная инвалидация кэша ленты и карточки в Redis | At-Least-Once + Идемпотентный `update_one` |
| **`ArticleViewedUnique`** *(планируется в брокере)* | `article` | `POST /api/v1/articles/{id}/view` | `legacy_id`, `user_id`, `viewed_at`, `trending_score` | Analytics ClickHouse / PostgreSQL batch counter sync, Recommendation Engine | At-Least-Once (ключ дедубликации `legacy_id:user_id:date`) |
| **`CommentPosted`** *(планируется в брокере)* | `comment` | `POST /api/v1/articles/{id}/comments` | `comment_id`, `article_legacy_id`, `user_id` | Notification Service (уведомление автора), Anti-Spam Moderator, Cache Invalidator | At-Least-Once по `comment_id` |
| **`DailyReportMaterialized`** *(планируется в брокере)* | `report` | Cron / `sprint7_incremental_report.py` | `report_name`, `updated_groups_count`, `watermark` | Redis Cache Warmer (`cache:report:source:*`), BI Analytics Export | Idempotent Replace (`on: "_id"`) |
