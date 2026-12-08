# Итоговая архитектура и схема владения данными (Спринт 8)

## 1. Архитектурная схема полиглотной системы

```mermaid
flowchart TB
    Client["Клиент / Swagger OpenAPI / Load Test"] --> API["FastAPI Service (port 8000)\nCorrelation-ID, Pydantic Validation, Unified Errors"]
    
    API -->|"SSOT Записи, Подписки, Outbox\n(ACID + Flyway V1..V5)"| PG[("PostgreSQL 15\npostgres_db:5432\n3.02M+ rows")]
    API -->|"Проекции лент, $merge отчёты,\nКомментарии, Аналитика"| Mongos["MongoDB Router (mongos:27020)"]
    API -->|"Cache-Aside (STRING),\nTrending (ZSET), Dedup (SET), Lua"| Sentinel["Redis Sentinel Quorum (3x)\n26379..26381"]

    subgraph ShardedMongo["Шардированный кластер MongoDB (Sprint 7-8)"]
        Mongos --> ConfigRS["Config RS (3x)"]
        Mongos --> Shard1["Shard 1 RS"]
        Mongos --> Shard2["Shard 2 RS"]
    end

    subgraph RedisHA["Отказоустойчивый Redis HA (AOF + ACL)"]
        Sentinel --> RedisM["Redis Master (6379)"]
        RedisM -->|"Async Repl"| RedisR["Redis Replica (6380)"]
    end

    PG -.->|"Transactional Outbox / Backfill"| Mongos
```

---

## 2. Итоговая таблица владения данными (SSOT vs Проекции vs Оперативное состояние)

| Доменная сущность / Данные | Хранилище | Роль хранилища | Политика согласованности | Механизм синхронизации / восстановления |
|---|---|---|---|---|
| Учётные записи (`users`), подписки (`subscriptions`), справочники (`sources`, `categories`, `tags`) | **PostgreSQL** | **SSOT (Единый источник истины)** | Строгий ACID | Flyway миграции (`V1..V5`), внешние ключи, `CHECK`-ограничения |
| Очередь событий (`outbox_events`) | **PostgreSQL** | **SSOT событий изменений** | ACID (в одной транзакции с `news`) | Таблица Outbox (`V5__add_outbox_table.sql`), `FOR UPDATE SKIP LOCKED` |
| Исходные публикации (`news`), статусы модерации | **PostgreSQL** | **SSOT** | Строгий ACID | Синхронизация в MongoDB при публикации и через `POST /api/v1/outbox/dispatch` |
| Денормализованные карточки статей (`articles`), комментарии (`comments`), витрина `report_source_category` | **MongoDB (Sharded)** | **Read Projection & Document Store** | Eventual (`< 1s` для публикаций, `5m` для `$merge`-отчётов) | Шардирование `{ "source.source_id": "hashed" }`, backfill и Transactional Outbox |
| Кэш лент (`cache:feed:cat:*`), карточек, отчётов (`STRING`) | **Redis HA** | **Ускоритель чтения (Cache-Aside)** | Eventual (`TTL 300s ± 30s`) | Инвалидация при записи; при потере Redis — прозрачный **Fallback в MongoDB** |
| Живой рейтинг трендов (`trending:articles:*` `ZSET`), дедубликация (`dedup:*` `SET`), счётчики (`article:views:*`), `ratelimit:*` | **Redis HA** | **Оперативное высокоскоростное состояние** | Атомарно через Lua-скрипты | AOF `appendfsync everysec` + репликация + Sentinel Auto-Failover |

---

## 3. Воспроизводимый запуск системы и инфраструктурные профили

### Базовый запуск единой системы (PostgreSQL + Sharded MongoDB + Redis HA + FastAPI)
```bash
# 1. PostgreSQL (если не запущен)
docker compose up -d postgres

# 2. Шардированный MongoDB кластер (mongos на порту 27020)
docker compose --env-file .env.sprint07 -f docker-compose.mongo-sharded.yml --profile tools up -d

# 3. Redis HA (Master + Replica + 3 Sentinels), Flyway V5 миграция и FastAPI
docker compose -f docker-compose.sprint08.yml up -d --build --wait
```

### Отдельные инфраструктурные профили для ресурсоёмких экспериментов
- **Профиль `generator`** (генерация данных в PostgreSQL, изолирован от основного старта):
  ```bash
  docker compose -f docker-compose.sprint08.yml --profile generator run --rm generator-runner
  ```
- **Профиль `loadtest`** (нагрузочный тест Cache Stampede, проверка ACL/AOF и автоматического переключения Sentinel):
  ```bash
  docker compose -f docker-compose.sprint08.yml --profile loadtest run --rm loadtest-runner
  ```

### OpenAPI и интерактивная документация
- Swagger UI: `http://127.0.0.1:8000/docs`
- Статический файл контракта: [`openapi.json`](file:///mnt/c/Users/PC/OneDrive/Desktop/SQL/openapi.json)
