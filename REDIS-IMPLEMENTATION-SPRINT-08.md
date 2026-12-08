# Реализация Redis, ACL, Persistence и Политики Кэширования (Спринт 8)

## 1. Реестр ключей и структур данных

| Ключ | Структура | Назначение | Операции | TTL | Источник восстановления |
|---|---|---|---|---:|---|
| `cache:feed:cat:{cat_id}:top20` | `STRING` (JSON) | Кэш ТОП-20 популярных статей категории | `GET`, `SET EX`, `DEL` | `300s + rand(0..30)s` | MongoDB `articles` |
| `cache:report:source:{source_id}` | `STRING` (JSON) | Кэш отчёта источника из `$merge`-витрины | `GET`, `SET EX`, `DEL` | `300s + rand(0..30)s` | MongoDB `report_source_category` |
| `cache:article:{legacy_id}` | `STRING` (JSON) | Кэш карточки/сводки статьи | `GET`, `SET EX`, `DEL` | `300s` | MongoDB `articles` + PostgreSQL |
| `lock:cache:{cache_key}` | `STRING` (`"1"`) | Распределённый мьютекс против Cache Stampede | `SET NX EX 5`, `DEL` | `5s` | Эфемерный ключ (не требуется) |
| `dedup:articles:urls` | `SET` | Дедубликация публикуемых внешних URL | `SADD`, `EXPIRE` | `86400s` (24 ч) | PostgreSQL `news.external_url` + AOF |
| `dedup:views:{legacy_id}` | `SET` | Дедубликация просмотров `user_id` (внутри Lua) | `SADD`, `EXPIRE` | `86400s` (24 ч) | AOF `appendonlydir` |
| `article:views:{legacy_id}` | `STRING` (int) | Оперативный счётчик уникальных просмотров | `GET`, `INCR` (Lua) | Без TTL (или 30 д) | MongoDB `articles.metrics.views_count` |
| `trending:articles:{YYYY-MM-DD}` | `ZSET` | Дневной живой рейтинг популярных статей | `ZINCRBY` (Lua), `ZREVRANGE`, `ZSCORE` | `172800s` (48 ч) | AOF + фоллбэк на MongoDB |
| `ratelimit:comment:user:{uid}` | `STRING` (int) | Защита от спама (макс. 5 комментариев за 60с) | `INCR`, `EXPIRE 60` (Lua) | `60s` | Эфемерный счётчик |

---

## 2. Атомарные критические операции (Lua-скрипты в `app/storage.py`)

1. **`LUA_REGISTER_UNIQUE_VIEW`** ([`app/storage.py#L13-L35`](file:///mnt/c/Users/PC/OneDrive/Desktop/SQL/app/storage.py#L13-L35)):
   В рамках единого атомарного выполнения на сервере Redis проверяет уникальность просмотра в `SET` (`SADD dedup:views:{id} user_id`), и только если пользователь просматривает впервые (`added == 1`), увеличивает `STRING`-счётчик `article:views:{id}` и рейтинг дня в `ZSET` (`ZINCRBY trending:articles:{date} 1 article_id`). Исключает race condition при конкурентных запросах.
2. **`LUA_RATE_LIMIT`** ([`app/storage.py#L37-L53`](file:///mnt/c/Users/PC/OneDrive/Desktop/SQL/app/storage.py#L37-L53)):
   Атомарно увеличивает счётчик `ratelimit:comment:user:{uid}` и при первом вызове (`current == 1`) гарантированно выставляет `EXPIRE 60`, защищая ключ от «зависания без TTL» при падении клиента.

---

## 3. ACL, Безопасность и Persistence (`redis/users.acl`, `redis/redis-master.conf`)

- **ACL приложения (`news_app`):**
  - Пользователь `default` полностью отключён (`user default off`).
  - Отдельный пользователь приложения `news_app` ограничен префиксами ключей (`~cache:* ~trending:* ~dedup:* ~ratelimit:* ~lock:* ~metrics:* ~article:*`) и категориями команд (`+@read +@write +@sortedset +@set +@scripting +@connection +role`).
  - Явно запрещены опасные и административные команды: **`-@dangerous -flushall -flushdb -keys -config`**.
- **Выбор Persistence (AOF vs RDB):**
  - Выбран **AOF (`appendonly yes`, `appendfsync everysec`)** с гибридной RDB-преамбулой (`aof-use-rdb-preamble yes`).
  - Обоснование: для дневных рейтингов (`ZSET`), дедубликации и счётчиков просмотров RDB (с интервалом 5–15 минут) приводит к потере накопленной статистики за несколько минут при рестарте. AOF с `everysec` сбрасывает журнал на диск каждую секунду (потеря максимум 1 сек при крахе хоста) без блокировки основного потока команд на каждый `SET`.
  - Поведение после `docker restart redis_master` подтверждено тестом: ключи `STRING` и `ZSET` полностью восстановились с диска.
